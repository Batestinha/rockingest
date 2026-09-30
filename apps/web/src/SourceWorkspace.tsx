import { Alert, App, Button, Card, Checkbox, Descriptions, Empty, Image, Input, InputNumber, List, Modal, Pagination, Progress, Select, Space, Spin, Table, Tag, Timeline, Typography } from "antd";
import { ArrowLeft, FilePlus2, Globe2, RefreshCw, Settings2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ingestApi, uploadDocument, type CodexAuthStatus, type SourceDetail, type SourceQueueItem, type SourceSettingsStatus, type WebSource, type WorkspaceAccess } from "./api.js";
import { CatalogReferencePicker } from "./CatalogReferencePicker.js";
import { CatalogProposalReview } from "./CatalogProposalReview.js";
import { currentSourceCopyReceipt } from "./catalogReferences.js";

const { Text, Title, Paragraph } = Typography;
type Staged = { id:string;kind:"file"|"url";label:string;selected:boolean;file?:File;url?:string;sourceId?:string|undefined;result?:string|undefined;error?:string|undefined };
export type SourceSelection={documentId?:string|undefined;cycleId?:string|undefined;pageId?:string|undefined;tab?:"review"|"history"|undefined};
const friendly = (value:string) => value.replace(/([a-z])([A-Z])/gu,'$1 $2').replaceAll("_"," ").replace(/^./u,letter=>letter.toUpperCase());
const backgroundReviewBlockers=new Set([
  "Processing and automated review are still running",
  "Automated page review failed; Rockingest will retry automatically"
]);
const operatorReviewBlockers=(detail:SourceDetail)=>detail.workflowBlockers.filter(blocker=>!backgroundReviewBlockers.has(blocker));
const date = (value:string) => new Intl.DateTimeFormat(undefined,{dateStyle:"medium",timeStyle:"short"}).format(new Date(value));
const err = (reason:unknown) => reason instanceof Error ? reason.message : "The request failed.";
const record = (value:unknown):Record<string,unknown> => value&&typeof value==="object"&&!Array.isArray(value)?value as Record<string,unknown>:{};
const readable = (value:unknown):string => {
  if(value===null||value===undefined)return "—";
  if(typeof value==="string"||typeof value==="number"||typeof value==="boolean")return String(value);
  if(Array.isArray(value))return value.map(readable).join(", ");
  const object=record(value);
  if("value" in object)return readable(object.value);
  return JSON.stringify(value);
};
const agentDecisionColor=(decision:string)=>decision==="approved"?"green":decision==="edited"?"blue":decision==="rejected"?"red":"orange";
const eventLabels:Record<string,string>={input_captured:"Input captured",capture:"Capture staged",source_copied:"Prepared input copied to RockDB",
  parse:"Parser output",codex_interpretation:"Codex interpretation",page_approved:"Page approved",page_sent_back:"Reviewer feedback",
  diagnosis:"Codex diagnosis queued",successor_interpretation:"Successor interpretation",parser_gap:"Parser gap diagnosed",
  extraction_restarted:"Extraction restarted",group_sealed:"Fact group sealed",submission_succeeded:"Catalog submission succeeded",
  submission_failed:"Catalog submission failed",source_purged:"Live storage purged",capture_purged:"Capture storage purged",
  snapshot_discarded:"Snapshot cycle discarded",batch_abandoned:"Unsubmitted batch abandoned"};
function eventSummary(kind:string,details:unknown):string {
  const data=record(details);
  if(kind==="input_captured")return [readable(data.mediaType),typeof data.sha256==="string"?`SHA-256 ${data.sha256.slice(0,16)}…`:null].filter(Boolean).join(" · ");
  if(kind==="parse")return [readable(data.status),typeof data.error==="string"?data.error:null].filter(Boolean).join(" · ");
  if(kind==="codex_interpretation")return [readable(data.status),typeof data.summary==="string"?data.summary:null].filter(Boolean).join(" · ");
  if(kind==="page_sent_back"||kind==="diagnosis")return typeof data.feedbackPrompt==="string"?data.feedbackPrompt:"Reviewer feedback sent for diagnosis.";
  if(kind==="successor_interpretation"||kind==="parser_gap")return typeof data.rationale==="string"?data.rationale:"Codex recorded a diagnosis.";
  if(kind==="source_purged")return `Reason: ${readable(data.reason)}`;
  if(kind.startsWith("submission_"))return typeof data.errorCode==="string"?`Error: ${data.errorCode}`:"RockDB receipt recorded.";
  if(kind==="capture")return `Preparation ${readable(data.state)}`;
  return "Recorded in this cycle.";
}
function CycleTimeline({events}:{events:SourceDetail["timeline"]}){
  return <Card title="Processing history" extra={<Text type="secondary">Recorded events cannot be edited</Text>}>
    {events.length?<Timeline items={events.map(event=>({color:event.kind.includes("failed")?"red":event.kind.includes("approved")||event.kind.includes("succeeded")?"green":"blue",
      children:<div className="source-event"><Text strong>{eventLabels[event.kind]??friendly(event.kind)}</Text><Text type="secondary">{date(event.at)}</Text>
        <Paragraph>{eventSummary(event.kind,event.details)}</Paragraph><details><summary>Recorded evidence</summary><pre className="source-fact-json">{JSON.stringify(event.details,null,2)}</pre></details></div>}))}/>:<Empty description="No processing events recorded yet"/>}
  </Card>;
}

function AddSources({onFinished,onOpen}:{onFinished:()=>void;onOpen:(sourceId:string)=>void}) {
  const {message}=App.useApp();
  const [staged,setStaged]=useState<Staged[]>([]);
  const [urlText,setUrlText]=useState("");
  const [captureDays,setCaptureDays]=useState(30);
  const [busy,setBusy]=useState(false);
  const addFiles=(files:FileList|null)=>{
    if(!files)return;
    setStaged(items=>[...items,...Array.from(files,file=>({id:crypto.randomUUID(),kind:"file" as const,label:file.name,selected:true,file}))]);
  };
  const addUrls=()=>{
    const urls=urlText.split(/\r?\n/u).map(value=>value.trim()).filter(Boolean);
    setStaged(items=>[...items,...urls.map(url=>({id:crypto.randomUUID(),kind:"url" as const,label:url,selected:true,url}))]);
    setUrlText("");
  };
  const begin=async()=>{
    setBusy(true);
    const selected=staged.filter(item=>item.selected&&!item.sourceId);
    let succeeded=0;
    for(const item of selected){
      setStaged(items=>items.map(current=>current.id===item.id?{...current,result:"Starting",error:undefined}:current));
      try{
        if(item.kind==="file"&&item.file){
          const result=await uploadDocument(item.file);
          setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:false,sourceId:result.capture.id,result:`Queued capture ${result.capture.id}`}:current));
          succeeded++;
        }else if(item.url){
          const result=await ingestApi.createWebSource({startUrl:item.url,checkIntervalMinutes:Math.round(captureDays*1440)});
          setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:false,sourceId:result.webSource.id,result:`Monitoring ${result.webSource.id}`}:current));
          succeeded++;
        }
      }catch(reason){
        setStaged(items=>items.map(current=>current.id===item.id?{...current,result:undefined,error:err(reason)}:current));
      }
    }
    setBusy(false);onFinished();
    void message.info(`${succeeded} source${succeeded===1?"":"s"} started${succeeded===selected.length?"":`; ${selected.length-succeeded} need another try`}.`);
  };
  return <Card title="Add sources">
    <Space direction="vertical" className="full-width" size="middle">
      <Space wrap align="start">
        <label className="source-file-picker"><FilePlus2 size={16}/> Choose files<input type="file" multiple accept=".pdf,.docx,.zip,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp" onChange={event=>{addFiles(event.target.files);event.target.value="";}} /></label>
        <div style={{minWidth:280,flex:1}}><Input.TextArea aria-label="URLs to monitor" placeholder="Paste one URL per line" rows={2} value={urlText} onChange={event=>setUrlText(event.target.value)}/><Button icon={<Globe2 size={15}/>} onClick={addUrls} disabled={!urlText.trim()}>Add URLs</Button></div>
      </Space>
      <Space wrap><Text>Capture URLs every</Text><InputNumber aria-label="New URL capture interval in days" value={captureDays}
        min={5/1440} max={365} precision={6} disabled={busy} onChange={value=>{if(value!==null)setCaptureDays(value);}}/><Text>days</Text>
        <Text type="secondary">Monthly by default (30 days). Manual capture is also available.</Text></Space>
      {staged.length?<><div className="source-stage-toolbar"><Text strong>{staged.length} staged source{staged.length===1?"":"s"}</Text>
        <Space><Button size="small" disabled={busy} onClick={()=>setStaged(items=>items.map(item=>({...item,selected:!item.sourceId})))}>Select all</Button>
          <Button size="small" disabled={busy} onClick={()=>setStaged(items=>items.map(item=>({...item,selected:false})))}>Clear selection</Button></Space></div>
        <List size="small" dataSource={staged} renderItem={item=><List.Item actions={[
          ...(item.sourceId?[<Button key="open" type="link" onClick={()=>onOpen(item.sourceId!)}>Open source</Button>]:[]),
          <Button key="remove" type="link" disabled={busy} onClick={()=>setStaged(items=>items.filter(current=>current.id!==item.id))}>Remove</Button>]}>
        <Checkbox checked={item.selected} disabled={busy||Boolean(item.sourceId)} onChange={event=>setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:event.target.checked}:current))} />
        <Space direction="vertical" size={0} style={{flex:1,marginLeft:12,minWidth:0}}><Text ellipsis>{item.label}</Text>
          {item.result?<Text type="success">{item.result}</Text>:null}{item.error?<Text type="danger">{item.error}</Text>:null}
        </Space><Tag>{item.kind==="file"?"File":"URL"}</Tag>
      </List.Item>}/></>:null}
      <Button type="primary" loading={busy} disabled={!staged.some(item=>item.selected&&!item.sourceId)} onClick={()=>void begin()}>Begin ingestion</Button>
    </Space>
  </Card>;
}

function WebCaptureControls({sourceId,access,onCaptureQueued}:{sourceId:string;access:WorkspaceAccess;onCaptureQueued:()=>void}){
  const {message}=App.useApp();
  const [source,setSource]=useState<WebSource>();
  const [loadError,setLoadError]=useState<string>();
  const [days,setDays]=useState(30);
  const [automatic,setAutomatic]=useState(true);
  const [maxPages,setMaxPages]=useState(500);
  const [maxAssets,setMaxAssets]=useState(128);
  const [assetMiB,setAssetMiB]=useState(128);
  const [totalMiB,setTotalMiB]=useState(2048);
  const [totalAssetMiB,setTotalAssetMiB]=useState(1920);
  const [assetHostsText,setAssetHostsText]=useState("");
  const [busy,setBusy]=useState(false);
  const load=useCallback(async()=>{
    try{const {webSource}=await ingestApi.webSource(sourceId);setSource(webSource);
      setDays(webSource.checkIntervalMinutes/1440);setAutomatic(webSource.monitoringStatus==="active");
      setMaxPages(typeof webSource.crawlConfig.maxPages==="number"?webSource.crawlConfig.maxPages:500);setLoadError(undefined);
      setMaxAssets(Number(webSource.crawlConfig.maxAssetsPerPage??128));
      setAssetMiB(Number(webSource.crawlConfig.maxAssetBytes??134217728)/1048576);
      setTotalMiB(Number(webSource.crawlConfig.maxTotalBytes??2147483648)/1048576);
      setTotalAssetMiB(Number(webSource.crawlConfig.maxTotalAssetBytes??2013265920)/1048576);
      setAssetHostsText(Array.isArray(webSource.crawlConfig.allowedAssetHosts)?webSource.crawlConfig.allowedAssetHosts.join("\n"):"");
    }catch(reason){setLoadError(err(reason));}
  },[sourceId]);
  useEffect(()=>{setSource(undefined);void load();},[load]);
  const save=async()=>{
    if(!source)return;setBusy(true);
    try{await ingestApi.updateWebSource(sourceId,{monitoringStatus:automatic?"active":"paused",
      checkIntervalMinutes:Math.round(days*1440),crawlConfig:{...source.crawlConfig,maxPages,
        maxAssetsPerPage:maxAssets,maxAssetBytes:Math.round(assetMiB*1048576),
        maxTotalBytes:Math.round(totalMiB*1048576),maxTotalAssetBytes:Math.round(totalAssetMiB*1048576),
        allowedAssetHosts:assetHostsText.split(/[,\s]+/u).filter(Boolean)}});
      await load();onCaptureQueued();void message.success("Capture settings saved.");
    }catch(reason){void message.error(err(reason));}finally{setBusy(false);}
  };
  const capture=async()=>{
    setBusy(true);
    try{await ingestApi.checkWebSource(sourceId);await load();onCaptureQueued();void message.success("Manual capture queued.");}
    catch(reason){void message.error(err(reason));}finally{setBusy(false);}
  };
  const archived=source?.monitoringStatus==="archived";
  const interval=Math.round(days*1440);
  const valid=interval>=5&&interval<=525600&&Number.isInteger(maxPages)&&maxPages>=1&&maxPages<=5000&&
    Number.isInteger(maxAssets)&&maxAssets>=0&&maxAssets<=200&&assetMiB>=0.0625&&assetMiB<=128&&
    totalMiB>=1&&totalMiB<=2048&&totalAssetMiB>=0&&totalAssetMiB<=totalMiB;
  const changed=Boolean(source&&(interval!==source.checkIntervalMinutes||automatic!==(source.monitoringStatus==="active")||
    maxPages!==(source.crawlConfig.maxPages??500)||maxAssets!==(source.crawlConfig.maxAssetsPerPage??128)||
    Math.round(assetMiB*1048576)!==(source.crawlConfig.maxAssetBytes??134217728)||
    Math.round(totalMiB*1048576)!==(source.crawlConfig.maxTotalBytes??2147483648)||
    Math.round(totalAssetMiB*1048576)!==(source.crawlConfig.maxTotalAssetBytes??2013265920)||
    JSON.stringify(assetHostsText.split(/[,\s]+/u).filter(Boolean))!==JSON.stringify(source.crawlConfig.allowedAssetHosts??[])));
  return <Card title="URL capture settings">
    {loadError?<Alert type="error" message="Capture settings unavailable" description={loadError} action={<Button onClick={()=>void load()}>Retry</Button>}/>:!source?<Spin/>:
      <Space direction="vertical" size="middle" className="full-width">
        <Space wrap><Checkbox checked={automatic} disabled={!access.operate||busy||archived} onChange={event=>setAutomatic(event.target.checked)}>Automatic captures</Checkbox>
          <Text>Every</Text><InputNumber aria-label="URL capture interval in days" value={days} min={5/1440} max={365} precision={6}
            disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setDays(value);}}/><Text>days</Text>
          {interval===43200?<Tag>Monthly</Tag>:null}</Space>
        <Space wrap><Text>Maximum pages per capture</Text><InputNumber aria-label="Maximum pages per capture" value={maxPages} min={1} max={5000} precision={0}
          disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setMaxPages(value);}}/></Space>
        <details><summary>Image and download limits</summary><Space direction="vertical" className="full-width">
          <Space wrap><Text>Assets per page</Text><InputNumber aria-label="Maximum assets per page" value={maxAssets} min={0} max={200} precision={0}
            disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setMaxAssets(value);}}/></Space>
          <Space wrap><Text>Largest asset (MiB)</Text><InputNumber aria-label="Maximum asset size in MiB" value={assetMiB} min={0.0625} max={128} precision={6}
            disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setAssetMiB(value);}}/></Space>
          <Space wrap><Text>Total capture (MiB)</Text><InputNumber aria-label="Maximum capture size in MiB" value={totalMiB} min={1} max={2048} precision={6}
            disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setTotalMiB(value);}}/></Space>
          <Space wrap><Text>All assets combined (MiB)</Text><InputNumber aria-label="Maximum combined asset size in MiB" value={totalAssetMiB} min={0} max={totalMiB} precision={6}
            disabled={!access.operate||busy||archived} onChange={value=>{if(value!==null)setTotalAssetMiB(value);}}/></Space>
          <div><Text>External asset hosts</Text><Input.TextArea aria-label="Allowed external asset hosts" value={assetHostsText} rows={2}
            placeholder="One hostname per line, such as images.example.com" disabled={!access.operate||busy||archived}
            onChange={event=>setAssetHostsText(event.target.value)}/></div>
          <Text type="secondary">The total capture limit includes downloaded assets. Worker limits may impose a lower ceiling. External asset hosts require an explicit source allowlist.</Text>
        </Space></details>
        <Text type="secondary">Monthly means every 30 days. You can run a manual capture with automatic captures turned off. A capture that hits its page, byte, or time limits is retained as partial.</Text>
        <Text>Next automatic capture: {source.monitoringStatus==="active"&&source.nextCheckAt?date(source.nextCheckAt):"Not scheduled"}</Text>
        {access.operate&&!archived?<Space wrap><Button loading={busy} disabled={!changed||!valid} onClick={()=>void save()}>Save capture settings</Button>
          <Button disabled={busy||changed||["queued","processing"].includes(source.latestCheckStatus??"")} onClick={()=>void capture()}>Capture now</Button>
          {changed?<Text type="secondary">Save the settings before capturing.</Text>:null}</Space>:null}
      </Space>}
  </Card>;
}

function GlobalControls({access}:{access:WorkspaceAccess}){
  const {message,modal}=App.useApp();
  const [control,setControl]=useState<{state:"active"|"suspended";revision:number}>();
  const [busy,setBusy]=useState(false);
  const reload=useCallback(()=>{if(access.operate)void ingestApi.automationControl().then(setControl).catch(reason=>void message.error(err(reason)));},[access.operate,message]);
  useEffect(reload,[reload]);
  const act=async(action:"suspend"|"continue"|"end_all")=>{
    if(!control)return;
    setBusy(true);
    try{setControl(await ingestApi.changeAutomation({requestId:crypto.randomUUID(),expectedRevision:control.revision,action}));}
    catch(reason){void message.error(err(reason));reload();}
    finally{setBusy(false);}
  };
  if(!access.operate)return null;
  return <Card size="small" title="Automation" extra={<Tag color={control?.state==="suspended"?"orange":"green"}>{control?.state??"Loading"}</Tag>}>
    <Space wrap>
      {control?.state==="active"?<Button disabled={busy} onClick={()=>void act("suspend")}>Suspend all automation</Button>:
        <Button disabled={busy} onClick={()=>void act("continue")}>Continue all automation</Button>}
      <Button danger disabled={busy} onClick={()=>modal.confirm({title:"End all active cycles?",content:"Each ended cycle keeps its history. A later run starts a new cycle.",okText:"End all active cycles",okButtonProps:{danger:true},onOk:()=>act("end_all")})}>End all active cycles</Button>
    </Space>
  </Card>;
}

export function SourceQueueScreen({access,onOpen}:{access:WorkspaceAccess;onOpen:(id:string)=>void}){
  const {message}=App.useApp();
  const [q,setQ]=useState("");const [status,setStatus]=useState("all");const [page,setPage]=useState(1);
  const [items,setItems]=useState<SourceQueueItem[]>([]);const [total,setTotal]=useState(0);
  const [loading,setLoading]=useState(true);const [revision,setRevision]=useState(0);
  const [loadError,setLoadError]=useState<string>();
  useEffect(()=>{
    let stopped=false;let timer:ReturnType<typeof setTimeout>;
    setLoading(true);setItems([]);
    const poll=async()=>{
      try{const result=await ingestApi.sourceQueue(q,status,30,(page-1)*30);
        if(!stopped){setItems(result.items);setTotal(result.total);setLoading(false);setLoadError(undefined);timer=setTimeout(()=>void poll(),result.pollAfterMs);}}
      catch(reason){if(!stopped){setLoading(false);setLoadError(err(reason));timer=setTimeout(()=>void poll(),30000);}}
    };
    void poll();return()=>{stopped=true;clearTimeout(timer);};
  },[q,status,page,revision,message]);
  return <Space direction="vertical" size="large" className="full-width">
    <div className="page-heading"><div><Text className="eyebrow">ROCKINGEST</Text><Title level={2}>Source queue</Title></div>
      <Button icon={<RefreshCw size={16}/>} onClick={()=>setRevision(value=>value+1)}>Refresh</Button></div>
    {access.operate?<AddSources onFinished={()=>setRevision(value=>value+1)} onOpen={onOpen}/>:null}
    <GlobalControls access={access}/>
    {loadError?<Alert type="error" message="Source queue could not be loaded" description={loadError}
      action={<Button onClick={()=>setRevision(value=>value+1)}>Retry</Button>}/>:null}
    <Card title="Sources" extra={<Space wrap><Input.Search aria-label="Search sources" placeholder="Search sources" allowClear value={q} onChange={event=>{setQ(event.target.value);setPage(1);}}/>
      <Select aria-label="Status filter" value={status} style={{width:175}} onChange={value=>{setStatus(value);setPage(1);}} options={["all","processing","needs_attention","review","completed","suspended","ended","failed","removed"].map(value=>({value,label:friendly(value)}))}/></Space>}>
      <List loading={loading} dataSource={items} locale={{emptyText:"No sources match this filter."}}
        renderItem={item=><List.Item extra={<Button onClick={()=>onOpen(item.sourceId)}>Open source</Button>}>
          <List.Item.Meta title={<Space wrap><Text strong className="source-queue-name">{item.displayName}</Text><Tag>{item.sourceKind==="file"?"File":"URL"}</Tag></Space>}
            description={<Space wrap><Tag color={item.status==="failed"?"red":item.status==="needs_attention"?"orange":item.status==="review"?"gold":item.status==="completed"?"green":"blue"}>{friendly(item.status)}</Tag>
              {item.sourceKind==="web"?<Text>{item.snapshotCount} {item.snapshotCount===1?"snapshot":"snapshots"} · {friendly(item.monitorState??"active")} monitoring</Text>:
                <Text>{item.status==="completed"?"Receipt retained":item.cycleState?friendly(item.cycleState)+" cycle":"Preparing"}</Text>}
              {item.activity?.runStatus?<Tag color={item.activity.runStatus==="completed"?"green":item.activity.runStatus==="failed"?"orange":"blue"}>
                Source pages {item.activity.preparedPages}{item.activity.totalPages!=null?`/${item.activity.totalPages}`:""} · {friendly(item.activity.runStatus)}</Tag>:null}
              {item.activity&&item.activity.aiReviewed+item.activity.aiRunning+item.activity.aiQueued+
                item.activity.aiRateLimited+item.activity.aiFailed>0?<Tag color={item.activity.aiFailed?"orange":
                item.activity.aiRunning+item.activity.aiQueued+item.activity.aiRateLimited?"blue":"green"}>
                Catalog AI {item.activity.aiReviewed} reviewed{item.activity.aiRunning?` · ${item.activity.aiRunning} running`:""}
                {item.activity.aiQueued?` · ${item.activity.aiQueued} queued`:""}
                {item.activity.aiRateLimited?` · ${item.activity.aiRateLimited} rate limited`:""}
                {item.activity.aiFailed?` · ${item.activity.aiFailed} failed`:""}</Tag>:null}
              {item.topo?<Tag color={item.topo.state==="completed"?"green":item.topo.state==="failed"?"orange":"blue"}>
                Topo records {item.topo.job?`${item.topo.job.completedPages}/${item.topo.job.totalPages} model pages`:friendly(item.topo.state)}
                {item.topo.reviewStatus==="approved"?" · Final Stamp recorded":""}</Tag>:null}
              <Text type="secondary">{date(item.createdAt)}</Text></Space>}/>
        </List.Item>}/>
      {total>30?<Pagination current={page} pageSize={30} total={total} showSizeChanger={false} onChange={setPage}/>:null}
    </Card>
  </Space>;
}

function PageReview({detail,sourceId,reload,access,readOnly,onOpenTopo,initialPageId,onPageChange}:{detail:SourceDetail;sourceId:string;reload:()=>void;access:WorkspaceAccess;readOnly:boolean;onOpenTopo:(pageId:string)=>void;
  initialPageId?:string|undefined;onPageChange:(pageId?:string)=>void}){
  const {message}=App.useApp();const [feedback,setFeedback]=useState<Record<string,string>>({});
  const [busy,setBusy]=useState<string>();
  const [selectedPageId,setSelectedPageId]=useState<string|undefined>(initialPageId);
  const [factQuery,setFactQuery]=useState("");
  const [factPage,setFactPage]=useState(1);
  const [imageFailed,setImageFailed]=useState<string>();
  useEffect(()=>{setSelectedPageId(initialPageId);setFactQuery("");setFactPage(1);},[initialPageId]);
  const page=detail.pages.find(item=>item.id===selectedPageId)??detail.pages.find(item=>item.decision==="pending")??detail.pages[0];
  if(!page)return null;
  const preparing=["queued","processing"].includes(detail.cycle?.runStatus??"");
  const captureComplete=detail.source.kind!=="web"||detail.source.snapshotStatus==="completed";
  const catalogFeedbackReady=captureComplete&&page.runtimeReview?.state==="succeeded";
  const aiReviewedPages=detail.pages.filter(item=>item.runtimeReview?.state==="succeeded").length;
  const aiRunningPages=detail.pages.filter(item=>item.runtimeReview?.state==="running").length;
  const aiQueuedPages=detail.pages.filter(item=>item.runtimeReview?.state==="queued").length;
  const aiWaitingPages=detail.pages.filter(item=>item.runtimeReview?.state==="rate_limited").length;
  const aiRetryPendingPages=detail.pages.filter(item=>item.runtimeReview?.automaticRetryPending).length;
  const aiFailedPages=detail.pages.filter(item=>!item.runtimeReview?.automaticRetryPending&&
    ["failed","cancelled"].includes(item.runtimeReview?.state??"")).length;
  const preparationProgress=`Extraction: ${detail.ingestion?.completedPages??detail.pages.length}${detail.ingestion?.totalPages?`/${detail.ingestion.totalPages}`:""} pages stored`;
  const aiProgress=`Catalog AI page review: ${aiReviewedPages} complete${aiRunningPages?`, ${aiRunningPages} running`:""}${aiQueuedPages?`, ${aiQueuedPages} queued`:""}${aiWaitingPages?`, ${aiWaitingPages} rate limited`:""}${aiRetryPendingPages?`, ${aiRetryPendingPages} retry pending`:""}${aiFailedPages?`, ${aiFailedPages} failed`:""}`;
  const aiActivity=aiReviewedPages+aiRunningPages+aiQueuedPages+aiWaitingPages+aiRetryPendingPages+aiFailedPages>0;
  const decide=async(page:SourceDetail["pages"][number],decision:"approved"|"sent_back")=>{
    if(!detail.revision)return;
    setBusy(page.id);
    try{const result=await ingestApi.pageDecision(sourceId,page.id,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,
      evidenceSha256:page.evidenceSha256,proposedOutputSha256:page.proposedOutputSha256,decision,
      ...(decision==="sent_back"?{feedbackPrompt:feedback[page.id]!.trim()}: {})});
      setSelectedPageId(undefined);
      onPageChange();
      reload();
      if(result.publication?.state==="failed")
        void message.error(`Page approved. Catalog submission needs attention (${result.publication.code??"failed"}).`);
      else if(result.publication?.state==="waiting"&&result.publication.blockers?.length)
        void message.warning(`Page approved. ${result.publication.blockers.join("; ")}`);
      else void message.success(decision==="approved"?"Page approved":"Feedback recorded");}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(undefined);}
  };
  const canDecide=!detail.topo&&catalogFeedbackReady&&access.review&&!readOnly&&detail.cycle?.state==="active"&&detail.copyReady&&
    detail.cycle.runStatus==="completed"&&!detail.readiness?.processing&&!detail.batches.length;
  const retryRuntime=async()=>{
    if(!detail.revision||!page.runtimeReview?.retryable)return;
    setBusy(page.id);
    try{
      await ingestApi.retrySourceRuntimeReview(sourceId,page.id,{requestId:crypto.randomUUID(),
        expectedRevision:detail.revision,jobId:page.runtimeReview.jobId});
      void message.success('Automated Catalog page review queued. Compare and approve its results after it finishes.');
    }catch(reason){void message.error(err(reason));}finally{setBusy(undefined);reload();}
  };
  const sourceTables=page.sourceTables.map(record).filter(table=>Array.isArray(table.headers)&&Array.isArray(table.rows));
  const aiFindings=catalogFeedbackReady?detail.issues.filter(issue=>issue.pageId===page.id&&issue.kind==="finding"):[];
  const aiDecisions=catalogFeedbackReady?page.unresolvedFacts.filter(fact=>fact.agentReview):[];
  const decision=(item:SourceDetail["pages"][number])=>detail.topo?
    detail.topo.state==="completed"?"Approved":item.topoReview?.visualStatus==="verified"?"Image reviewed":
      item.topoReview?.visualStatus==="needs_correction"?"Needs correction":"Review pending":
      item.runtimeReview?.state==="succeeded"?preparing?"AI reviewed · extraction ongoing":item.decision==="pending"?"AI reviewed · human decision pending":friendly(item.decision):
      item.runtimeReview?.state==="queued"&&item.runtimeReview.automaticRetry?"AI retry scheduled":
      item.runtimeReview?.automaticRetryPending?"AI retry pending":
      item.runtimeReview?.state?`AI review ${friendly(item.runtimeReview.state).toLowerCase()}`:preparing?"Extracting":"AI review pending";
  return <Card title={detail.topo?"Topo page review":aiActivity?
    "Extraction and AI page review":"Source extraction"} extra={<Text type="secondary">{detail.topo?
    `${detail.pages.filter(item=>item.topoReview?.visualStatus==="verified").length} of ${detail.pages.length} images reviewed · ${detail.topo.state==="completed"?"Export approved":"Export approval pending"}`:
    aiActivity?`${preparationProgress} · ${aiProgress} · ${detail.pages.filter(item=>item.decision==="approved").length} human approved`:
    `${preparationProgress} · AI feedback pending`}</Text>}>
    <div className="source-page-selector" role="group" aria-label="Pages to review">
      {detail.pages.map(item=><Button key={item.id} type={item.id===page.id?"primary":"default"}
        onClick={()=>{setSelectedPageId(item.id);setFactQuery("");setFactPage(1);onPageChange(item.id);}} aria-current={item.id===page.id?"page":undefined}>
        Page {item.pageNumber} <span className="source-page-decision">{decision(item)}</span></Button>)}
    </div>
    <Space wrap className="source-page-statuses" aria-label={`Page ${page.pageNumber} activity`}>
      <Tag color="green">Source page stored</Tag>
      <Tag color={page.runtimeReview?.state==="succeeded"?"green":
        page.runtimeReview?.state==="failed"&&!page.runtimeReview.automaticRetryPending?"orange":"blue"}>
        Catalog AI: {page.runtimeReview?.state==="queued"&&page.runtimeReview.automaticRetry?
          "Retry scheduled":page.runtimeReview?.automaticRetryPending?"Retry pending":
          page.runtimeReview?friendly(page.runtimeReview.state):"Waiting"}</Tag>
      {detail.topo?<Tag color={detail.topo.revisionCurrent?"green":detail.topo.state==="failed"?"orange":"blue"}>
        Topo records: {detail.topo.revisionCurrent?"Current revision":friendly(detail.topo.state)}</Tag>:null}
      <Tag color={detail.topo?page.topoReview?.visualStatus==="verified"?"green":"default":page.decision==="approved"?"green":"default"}>
        Human check: {detail.topo?friendly(page.topoReview?.visualStatus??"pending"):friendly(page.decision)}</Tag>
    </Space>
    <div className="source-page-review" key={`review-${page.id}`}>
      <div className="source-page-evidence" role="region" aria-label="Original source page" tabIndex={0}><Title level={5}>Source page {page.pageNumber}</Title>
        {page.sourceUrl?<a href={page.sourceUrl} target="_blank" rel="noreferrer">Open source URL</a>:null}
        {page.imageUrl?<Image src={page.imageUrl} alt={`Source page ${page.pageNumber}`} width="100%"
          fallback="" onError={()=>setImageFailed(page.id)} />:null}
        {imageFailed===page.id?<Alert type="error" message="Page image could not be loaded"
          description="The visual source evidence is unavailable. Refresh or inspect the processing history."/>:null}
        {!page.imageUrl?<Empty description="No source image for this page. See the extracted text below."/>:null}
      </div>
      <div className="source-page-facts" role="region" aria-label="Page records and review" tabIndex={0}><div className="source-review-heading"><Title level={5}>{detail.topo?"Topo records and Catalog AI review":catalogFeedbackReady?"AI reviewer results":"AI page review"}</Title>
        <Tag>{detail.topo||catalogFeedbackReady?decision(page):!captureComplete?"Partial capture":preparing?"In progress":"Waiting for AI review"}</Tag></div>
        {preparing&&catalogFeedbackReady&&!detail.topo?<Alert type="info" message="AI reviewed this page while extraction continues"
          description="Reviewer findings are available below. Human page decisions become available after the remaining source pages finish."/>:null}
        {page.runtimeReview&&['failed','cancelled','queued','running','rate_limited'].includes(page.runtimeReview.state)?
          <Alert className="source-runtime-review" type={page.runtimeReview.automaticRetryPending?'info':
            ['failed','cancelled'].includes(page.runtimeReview.state)?'warning':'info'}
            message={page.runtimeReview.state==='queued'&&page.runtimeReview.automaticRetry?
              'Catalog AI review retry scheduled':page.runtimeReview.automaticRetryPending?
              'Catalog AI review retry pending':`Catalog AI page review ${friendly(page.runtimeReview.state).toLowerCase()}`}
            description={page.runtimeReview.automaticRetryPending?
              `The previous attempt ${page.runtimeReview.errorCode==='codex_timeout'?'timed out':
                page.runtimeReview.errorCode==='codex_run_failed'?'did not complete':'failed'}. Rockingest will queue another attempt automatically.`:
              page.runtimeReview.state==='queued'&&page.runtimeReview.automaticRetry?
              'Rockingest is retrying this page automatically.':
              page.runtimeReview.errorCode?`Recorded code: ${page.runtimeReview.errorCode}`:
              'This review checks Catalog candidates independently of topo record verification.'}
            action={!detail.topo&&page.runtimeReview.retryable?<Button aria-label="Retry automated page review" loading={busy===page.id}
              disabled={!access.operate||readOnly||Boolean(detail.batches.length)||Boolean(busy)} onClick={()=>void retryRuntime()}>Retry automated page review</Button>:undefined}/>:null}
        {!detail.topo&&!catalogFeedbackReady?<Paragraph>
          {!captureComplete?"This capture is partial. Available source pages are shown on the left.":
            preparing?"Extraction of the remaining pages continues.":"The source pages have been read and stored."}
          {" "}This page's AI reviewer findings will appear here when its review finishes.
        </Paragraph>:null}
        {detail.topo?<Space direction="vertical" className="full-width">
          <Alert type={detail.topo.revisionCurrent?"info":"warning"} message={detail.topo.revisionCurrent?
            "Source-bound topo facts":"Previous topo revision"} description={detail.topo.revisionCurrent?
            "Compare the facts and citations with this source page. Image review and immutable export approval are recorded in topo review.":
            "Extraction is producing a new revision. These retained facts are not the result of the current model job."}/>
          <Button onClick={()=>onOpenTopo(page.id)}>Review this page in topo records</Button>
          {(page.topoFacts??[]).length?<><Input.Search aria-label="Search facts on this page" placeholder="Search facts on this page" allowClear
            value={factQuery} onChange={event=>{setFactQuery(event.target.value);setFactPage(1);}}/>
            <Text type="secondary">{page.topoFacts!.length} source facts on this page</Text>
            <List className="source-topo-facts" size="small" pagination={{pageSize:5,current:factPage,onChange:setFactPage,showSizeChanger:false}}
              dataSource={(page.topoFacts??[]).filter(fact=>JSON.stringify(fact.fields).toLocaleLowerCase().includes(factQuery.toLocaleLowerCase()))}
              locale={{emptyText:"No facts match this search"}} renderItem={fact=><List.Item>
            <div className="source-fact" data-record-key={fact.key}><div className="source-review-heading"><Text strong>{readable(fact.fields.name||fact.fields.heading||`Unnamed ${friendly(fact.kind).toLowerCase()}`)}</Text><Tag>{friendly(fact.kind)}</Tag></div>
              {Object.entries(fact.fields).filter(([key])=>key!=="name"&&key!=="heading"&&!/^parent.*RecordKey$/u.test(key)).map(([key,value])=><div className="source-fact-field" key={key}><Text type="secondary">{friendly(key)}</Text><Text>{readable(value)}</Text></div>)}
              <div className="source-citations"><Text strong>Citations</Text>{Object.entries(fact.citations).map(([field,value])=>{
                const citation=record(value),locator=record(citation.locator);
                return <div className="source-citation" key={field}><Text>{friendly(field)}: {readable(citation.sourceText)}</Text>
                  <Text type="secondary">Page {String(locator.pageNumber??page.pageNumber)}</Text>
                  <details><summary>Full citation</summary><pre className="source-fact-json">{JSON.stringify(value,null,2)}</pre></details></div>;
              })}</div>
              <details><summary>Complete retained record</summary><pre className="source-fact-json">{JSON.stringify(fact,null,2)}</pre></details>
            </div></List.Item>}/></>:<Empty description={detail.topo.job?.state==="succeeded"?"No topo facts are cited to this page":"Topo facts appear when the independent model passes finish"}/>}
        </Space>:null}
        {detail.topo&&catalogFeedbackReady?<Alert type="info" className="source-runtime-review"
          message="Catalog candidate AI results · separate from topo records"
          description="These findings concern Catalog candidates. Topo record issues, image checks and Final Stamp are handled in the topo workspace."/>:null}
        {aiFindings.length?<List header={<Text strong>AI reviewer feedback</Text>} size="small" dataSource={aiFindings} renderItem={issue=><List.Item>
            <Space direction="vertical"><Text strong>{friendly(issue.findingType??issue.kind)}</Text><Text>{issue.rationale}</Text>
              {issue.citedText?<Text type="secondary">Source: {issue.citedText}</Text>:null}</Space></List.Item>}/>:null}
        {aiDecisions.length?<List header={<Text strong>AI review decisions</Text>} size="small" dataSource={aiDecisions} renderItem={fact=><List.Item>
          <Space direction="vertical" size={2}><Text strong>{fact.displayName??friendly(fact.entityType)}</Text>
            <Tag color={agentDecisionColor(fact.agentReview!.decision)}>{friendly(fact.agentReview!.decision)}</Tag>
            <Text>{fact.agentReview!.rationale}</Text></Space>
        </List.Item>}/>:null}
        {catalogFeedbackReady&&page.facts.length?<List size="small" dataSource={page.facts} renderItem={fact=><List.Item>
          <div className="source-fact"><div className="source-review-heading"><Text strong>{fact.displayName??friendly(fact.entityType)}</Text><Tag>{friendly(fact.entityType)}</Tag></div>
            {fact.agentReview?<div className="source-agent-review"><Space wrap>
              <Tag color={agentDecisionColor(fact.agentReview.decision)}>Agent: {friendly(fact.agentReview.decision)}</Tag>
              <Tag>{friendly(fact.agentReview.status)}</Tag><Tag>{friendly(fact.agentReview.riskClass)} risk</Tag>
              {fact.agentReview.requiresHuman?<Tag color="orange">Human check required</Tag>:null}
            </Space><Paragraph>{fact.agentReview.rationale}</Paragraph>
              <Text type={fact.agentReview.checkedCitations?"secondary":"danger"}>
                {fact.agentReview.checkedCitations?"Agent checked citations":"Agent has not confirmed citations"}
              </Text></div>:fact.proposalStatus?<Text type="secondary">Agent review: {friendly(fact.proposalStatus)}</Text>:null}
            {Object.entries(record(fact.payload)).filter(([key])=>!["citation","citations","entityType","name"].includes(key)).map(([key,value])=><div className="source-fact-field" key={key}>
              <Text type="secondary">{friendly(key)}</Text><Text>{readable(value)}</Text></div>)}
            <div className="source-citations"><Text strong>Citations</Text>
              {Array.isArray(fact.citations)&&fact.citations.length?fact.citations.map((citation,index)=>{
                const cited=record(citation);return <div key={index} className="source-citation">
                  <Text>{typeof cited.sourceText==="string"?`“${cited.sourceText}”`:typeof cited.sourceUrl==="string"?cited.sourceUrl:`Citation ${index+1}`}</Text>
                  {typeof cited.pageNumber==="number"?<Text type="secondary">Page {cited.pageNumber}</Text>:null}
                  <details><summary>Full citation</summary><pre className="source-fact-json">{JSON.stringify(citation,null,2)}</pre></details></div>;})
                :<Text type="secondary">No citations supplied</Text>}</div>
            <details><summary>Complete proposed output</summary><pre className="source-fact-json">{JSON.stringify(fact.payload,null,2)}</pre></details>
          </div></List.Item>}/>:!detail.topo&&catalogFeedbackReady&&!aiDecisions.length&&!aiFindings.length?
          <Empty description="No Catalog facts proposed for this page"/>:null}
        {catalogFeedbackReady&&page.decision==="sent_back"&&page.feedbackPrompt?<Alert type="info" message="Feedback sent" description={page.feedbackPrompt}/>:null}
        {canDecide?<div className="source-page-actions"><Button aria-label="Approve page" type="primary" disabled={Boolean(detail.workflowBlockers.length)} loading={busy===page.id} onClick={()=>void decide(page,"approved")}>Approve page</Button>
          <Input.TextArea aria-label={`Feedback for page ${page.pageNumber}`} value={feedback[page.id]??""} onChange={event=>setFeedback(value=>({...value,[page.id]:event.target.value}))} placeholder="Describe what Codex should correct, with the evidence on this page." rows={3}/>
          <Button aria-label="Send back with feedback" disabled={!feedback[page.id]?.trim()} loading={busy===page.id} onClick={()=>void decide(page,"sent_back")}>Send back with feedback</Button></div>:null}
      </div>
    </div>
    <div className="source-page-extraction" key={`extraction-${page.id}`} role="region" aria-label="Extracted source" tabIndex={0}>
      <Title level={5}>Extracted source</Title>
      {sourceTables.map((table,index)=>{
        const headers=(table.headers as unknown[]).map(value=>typeof value==="string"?value:String(record(value).text??""));
        const rows=(table.rows as unknown[]).map((value,rowIndex)=>{
          const row=record(value),cells=Array.isArray(row.cells)?row.cells.map(record):[];
          return {key:String(row.rowIndex??rowIndex),...Object.fromEntries(headers.map((_header,columnIndex)=>
            [String(columnIndex),String(cells.find(cell=>Number(cell.columnIndex)===columnIndex)?.text??"")]))};
        });
        return <Table key={String(table.tableKey??index)} size="small" pagination={false} scroll={{x:"max-content"}}
          columns={headers.map((header,columnIndex)=>({title:header,dataIndex:String(columnIndex),key:String(columnIndex)}))}
          dataSource={rows}/>;
      })}
      {page.imageUrl||sourceTables.length?<details><summary>Extracted page text</summary><Paragraph className="source-text">{page.text||"No extracted text."}</Paragraph></details>
        :<Paragraph className="source-text">{page.text||"No page text was extracted. Inspect the processing history."}</Paragraph>}
    </div>
  </Card>;
}

function SourceWorkflow({detail,historical,onReview,onHistory,onOpenTopo}:{detail:SourceDetail;historical:boolean;
  onReview:()=>void;onHistory:()=>void;onOpenTopo:()=>void}){
  const processing=["queued","processing"].includes(detail.cycle?.runStatus??"");
  const captureIncomplete=detail.source.kind==="web"&&detail.source.snapshotStatus!=="completed";
  const capturePartial=captureIncomplete&&Boolean(detail.source.documentId);
  const topoSourceReady=Boolean(detail.source.documentId)&&detail.cycle?.runStatus==="completed"&&!captureIncomplete;
  const prepared=detail.ingestion?.completedPages??detail.pages.length;
  const total=detail.ingestion?.totalPages;
  const preparation=total?`${prepared} of ${total} pages prepared`:`${prepared} pages prepared`;
  const catalogReviewed=detail.pages.filter(page=>page.runtimeReview?.state==="succeeded").length;
  const catalogRunning=detail.pages.filter(page=>page.runtimeReview?.state==="running").length;
  const catalogQueued=detail.pages.filter(page=>page.runtimeReview?.state==="queued").length;
  const catalogRateLimited=detail.pages.filter(page=>page.runtimeReview?.state==="rate_limited").length;
  const catalogRetryPending=detail.pages.filter(page=>page.runtimeReview?.automaticRetryPending).length;
  const catalogFailed=detail.pages.filter(page=>!page.runtimeReview?.automaticRetryPending&&
    ["failed","cancelled"].includes(page.runtimeReview?.state??"")).length;
  const catalogReviewStarted=catalogReviewed+catalogRunning+catalogQueued+catalogRateLimited+catalogRetryPending+catalogFailed>0;
  const catalogProgress=`${catalogReviewed} reviewed${catalogRunning?` · ${catalogRunning} running`:""}${catalogQueued?` · ${catalogQueued} queued`:""}${catalogRateLimited?` · ${catalogRateLimited} rate limited`:""}${catalogRetryPending?` · ${catalogRetryPending} retry pending`:""}${catalogFailed?` · ${catalogFailed} failed`:""}`;
  const reviewed=detail.pages.filter(page=>detail.topo?page.topoReview?.visualStatus==="verified":page.decision==="approved").length;
  const batchDone=detail.batches.length>0&&detail.batches.every(batch=>batch.succeeded===batch.total);
  const failedRuntime=detail.pages.some(page=>page.runtimeReview?.retryable);
  const actionableBlockers=operatorReviewBlockers(detail);
  const topo=detail.topo;
  const ended=detail.retired||detail.cycle?.state==="ended"||detail.purgeReceipt;
  type WorkState="running"|"complete"|"waiting"|"attention"|"ready";
  const work:Array<{label:string;state:WorkState;detail:string;note?:string}>= [
    {label:"Capture",state:capturePartial?"attention":detail.source.documentId?"complete":"running",
      detail:capturePartial?"Partial capture":detail.source.documentId?"Original retained":"Waiting for source"},
    {label:"Read and store pages",state:detail.cycle?.runStatus==="failed"?"attention":processing?"running":
      detail.cycle?.runStatus==="completed"?"complete":"waiting",detail:preparation},
    {label:"Catalog AI page review",state:catalogFailed?"attention":catalogRunning||catalogQueued||catalogRateLimited||catalogRetryPending?"running":
      catalogReviewStarted&&catalogReviewed===detail.pages.length&&!processing?"complete":"waiting",
      detail:catalogReviewStarted?catalogProgress:"Waiting for prepared pages",
      note:"Reviews Catalog candidates page by page; this is separate from topo record verification."},
    {label:"Topo record model passes",state:topo?.state==="failed"?"attention":topo?.state==="processing"?"running":
      topo?.revisionCurrent?"complete":topoSourceReady?"ready":"waiting",
      detail:topo?.job?`${topo.job.completedPages}/${topo.job.totalPages} pages · ${friendly(topo.job.state)}`:
        topoSourceReady?"Ready to start from the complete source":"Waits for every source page"},
    {label:"Human evidence review",state:topo?.state==="completed"?"complete":topo?.state==="needs_attention"||
      topo?.state==="failed"?"attention":topo?.state==="review"?"ready":
      catalogFailed||!processing&&Boolean(actionableBlockers.length)?"attention":
      !processing&&detail.pages.length>0&&catalogReviewed===detail.pages.length&&detail.copyReady&&
        !detail.readiness?.processing?"ready":"waiting",
      detail:topo?`${reviewed}/${detail.pages.length} page images checked · ${topo.issueCount} structured findings`:
        `${reviewed}/${detail.pages.length} Catalog pages approved`,
      note:topo?"The Final Stamp is available only when the topo workspace reports this revision ready.":
        "Catalog page decisions open after source preparation and AI review finish."},
    {label:"RockDB source copy",state:detail.copyReady?"complete":"waiting",
      detail:detail.copyReady?"Source hash and size verified":"Source copy pending",
      note:topo?"Approved topo records remain available as Rockingest downloads. This rollout does not publish them to the live Catalog.":
        "Catalog proposals, when requested, have separate submission receipts."},
    ...(detail.batches.length?[{label:"Catalog proposals",state:batchDone?"complete":"waiting" as WorkState,
      detail:`${detail.batches.reduce((sum,batch)=>sum+batch.succeeded,0)} of ${detail.batches.reduce((sum,batch)=>sum+batch.total,0)} submission receipts recorded`}] : [])
  ];
  const color:Record<WorkState,string>={running:"blue",complete:"green",waiting:"default",attention:"orange",ready:"cyan"};
  const attentionNeeded=topo?topo.state==="needs_attention"||topo.state==="failed":
    Boolean(actionableBlockers.length||failedRuntime);
  const attention=historical?"This is a retained snapshot. Select the current snapshot to act on it.":
    ended?"This cycle is retained for its history and receipts.":detail.cycle?.state==="suspended"?
      "Processing is suspended.":capturePartial?"Inspect another complete capture or retry this capture.":
      !detail.source.documentId?"Waiting for the first captured source.":
      attentionNeeded?
        "Review the source-bound issues below and open the affected page or topo record.":
      topo?.state==="completed"?"Source review is complete. Download the approved topo records below.":
      processing||catalogRunning||catalogQueued||catalogRateLimited||catalogRetryPending||topo?.state==="processing"?
        "No action needed while background work continues. Completed pages can already be inspected.":
      topo?.revisionCurrent?"Open topo records to complete the source review and Final Stamp.":
      "Open the relevant work item when evidence becomes available.";
  return <Card title="Work on this source" className="source-workflow">
    <Space direction="vertical" className="full-width" size="middle">
      <Text type="secondary">These activities have separate status. Catalog AI review may finish on one page while other pages are still being read.</Text>
      <div className="source-activity-grid">{work.map(item=><div className="source-activity" key={item.label}>
        <Space wrap><Text strong>{item.label}</Text><Tag color={color[item.state]}>{friendly(item.state)}</Tag></Space>
        <Text>{item.detail}</Text>{item.note?<Text type="secondary">{item.note}</Text>:null}
      </div>)}</div>
      {processing&&total?<Progress percent={Math.min(100,Math.round(100*prepared/Math.max(1,total)))} aria-label="Source preparation progress"/>:null}
      {processing&&detail.ingestion?.checkpointAt?<Text type="secondary">Last completed-page checkpoint: {date(detail.ingestion.checkpointAt)}</Text>:null}
      <Paragraph className="source-next-action"><Text strong>Your attention: </Text>{attention}</Paragraph>
      <Space wrap>
        {detail.source.documentId&&!historical?<Button type={topo&&topo.state!=="processing"?"primary":"default"} onClick={onOpenTopo}>
          {topo?.state==="completed"?"Open approved topo records":topo?"Continue topo review":"Open topo workspace"}</Button>:null}
        {detail.pages.length&&!historical?<Button onClick={onReview}>Inspect source pages</Button>:null}
        <Button onClick={onHistory}>Inspect processing history</Button>
      </Space>
    </Space>
  </Card>;
}

function RockdbSourceStatus({detail}:{detail:SourceDetail}){
  const receipt=currentSourceCopyReceipt(detail);
  const total=detail.batches.reduce((sum,batch)=>sum+batch.total,0),submitted=detail.batches.reduce((sum,batch)=>sum+batch.succeeded,0);
  const preparing=detail.cycle?.runStatus!=="completed";
  return <Card title="RockDB source copy"><Space direction="vertical" className="full-width">
    <Space wrap><Tag color={detail.copyReady?"green":"orange"}>{detail.copyReady?"Source copy verified":preparing?"Waiting for source preparation":"Source copy pending"}</Tag>
      {total>0?<Text>{submitted} of {total} Catalog proposals submitted in recorded batches</Text>:null}</Space>
    {receipt?<><Text>RockDB verified {receipt.sizeBytes.toLocaleString()} bytes · {date(receipt.verifiedAt)}</Text>
      <Text type="secondary" style={{overflowWrap:"anywhere"}}>Source SHA-256 {receipt.sha256}</Text>
      <Text type="secondary" style={{overflowWrap:"anywhere"}}>Receipt SHA-256 {receipt.receiptSha256}</Text></>:null}
    {detail.topo?<Text>RockDB verifies the retained source copy. Topo record review, Final Stamp, and approved downloads stay in Rockingest; this rollout does not publish these records to the live Catalog.</Text>:null}
    {!detail.copyReady&&!preparing?<Text>RockDB source copy verification is pending.</Text>:null}
  </Space></Card>;
}

function GroupEditor({detail,sourceId,reload}:{detail:SourceDetail;sourceId:string;reload:()=>void}){
  const {message}=App.useApp();
  const facts=[...new Map(detail.pages.flatMap(page=>page.facts.map(fact=>[fact.id,
    {id:fact.id,label:`${fact.displayName??fact.entityType} · page ${page.pageNumber}`,entityType:fact.entityType,
      requiredParentFactIds:fact.requiredParentFactIds,
      namedParent:Boolean((fact.payload as Record<string,unknown>|null)?.parentName||
        ((fact.payload as Record<string,unknown>|null)?.selectedValues as Record<string,unknown>|undefined)?.parentName)} ] as const))).values()];
  type UiGroup={id:string;memberIds:string[];parents:Array<{factId:string;catalogEntityId:string;catalogVersion:number}>;
    targets:Array<{factId:string;catalogEntityId:string;baseCatalogVersion:number}>};
  const saved=Array.isArray(detail.grouping?.groups)?detail.grouping.groups as UiGroup[]:undefined;
  const defaults=()=>{
    const owner=new Map(facts.map(fact=>[fact.id,fact.id]));
    const find=(id:string):string=>{const parent=owner.get(id)!;if(parent===id)return id;const root=find(parent);owner.set(id,root);return root;};
    for(const fact of facts)for(const dependency of fact.requiredParentFactIds)if(owner.has(dependency))owner.set(find(fact.id),find(dependency));
    const members=new Map<string,string[]>();
    for(const fact of facts){const root=find(fact.id);members.set(root,[...(members.get(root)??[]),fact.id]);}
    return [...members.values()].map(memberIds=>({id:memberIds.slice().sort()[0]!,memberIds,parents:[],targets:[]}));
  };
  const [groups,setGroups]=useState<UiGroup[]>(()=>saved?.length?saved.map(group=>({...group,parents:group.parents??[],targets:group.targets??[]})):defaults());
  const [busy,setBusy]=useState(false);
  const moveFact=(factId:string,fromId:string,toId:string)=>setGroups(items=>{
    const from=items.find(group=>group.id===fromId),existing=items.find(group=>group.id===toId);
    if(!from||fromId===toId)return items;
    const destination=existing??{id:crypto.randomUUID(),memberIds:[],parents:[],targets:[]};
    const parents=from.parents.filter(item=>item.factId===factId),targets=from.targets.filter(item=>item.factId===factId);
    return [...items.map(group=>group.id===fromId?{...group,memberIds:group.memberIds.filter(id=>id!==factId),
      parents:group.parents.filter(item=>item.factId!==factId),targets:group.targets.filter(item=>item.factId!==factId)}:
      group.id===destination.id?{...group,memberIds:[...group.memberIds,factId],parents:[...group.parents,...parents],targets:[...group.targets,...targets]}:group),
      ...(existing?[]:[{...destination,memberIds:[factId],parents,targets}])].filter(group=>group.memberIds.length);
  });
  const mergeGroup=(fromId:string,toId:string)=>setGroups(items=>{
    const from=items.find(group=>group.id===fromId);
    if(!from||fromId===toId)return items;
    return items.filter(group=>group.id!==fromId).map(group=>group.id===toId?{...group,
      memberIds:[...group.memberIds,...from.memberIds],parents:[...group.parents,...from.parents],targets:[...group.targets,...from.targets]}:group);
  });
  const membership=new Map<string,string[]>();
  for(const group of groups)for(const factId of group.memberIds)membership.set(factId,[...(membership.get(factId)??[]),group.id]);
  const groupErrors=facts.flatMap(fact=>{
    const owners=membership.get(fact.id)??[];
    if(owners.length!==1)return [`${fact.label} must belong to exactly one batch.`];
    return fact.requiredParentFactIds.filter(parent=>membership.has(parent)&&!membership.get(parent)?.includes(owners[0]!))
      .map(()=>`${fact.label} must be in the same batch as its source parent.`);
  });
  const setParent=(groupId:string,factId:string,patch:Partial<{catalogEntityId:string;catalogVersion:number}>)=>
    setGroups(items=>items.map(group=>{if(group.id!==groupId)return group;
      const existing=group.parents.find(parent=>parent.factId===factId)??{factId,catalogEntityId:"",catalogVersion:0};
      return {...group,parents:[...group.parents.filter(parent=>parent.factId!==factId),{...existing,...patch}]};
    }));
  const setTarget=(groupId:string,factId:string,patch:Partial<{catalogEntityId:string;baseCatalogVersion:number}>)=>
    setGroups(items=>items.map(group=>{if(group.id!==groupId)return group;
      const existing=group.targets.find(target=>target.factId===factId)??{factId,catalogEntityId:"",baseCatalogVersion:0};
      return {...group,targets:[...group.targets.filter(target=>target.factId!==factId),{...existing,...patch}]};
    }));
  const save=async()=>{
    if(!detail.revision||groupErrors.length)return;
    setBusy(true);try{const result=await ingestApi.regroupSource(sourceId,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,
      groups:groups.map(group=>({...group,parents:group.parents.filter(parent=>parent.catalogEntityId||parent.catalogVersion),
        targets:group.targets.filter(target=>target.catalogEntityId||target.baseCatalogVersion)}))});
      if(result.publication?.state==="failed")
        void message.error(`Fact groups saved. Catalog submission needs attention (${result.publication.code??"failed"}).`);
      else if(result.publication?.state==="waiting"&&result.publication.blockers?.length)
        void message.warning(`Fact groups saved. ${result.publication.blockers.join("; ")}`);
      else void message.success("Fact groups saved");
      reload();}catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  if(!facts.length)return null;
  return <Card title="Catalog fact groups" extra={<Text type="secondary">Move a fact to split a batch, or merge complete batches.</Text>}>
    <Space direction="vertical" className="full-width" size="middle">
      {groupErrors.length?<Alert type="warning" message="Finish grouping before saving" description={groupErrors.join(" ")}/>:null}
      {groups.map((group,index)=><div key={group.id} className="source-batch"><div className="source-review-heading"><div><Text strong>Batch {index+1}</Text>
        <Text type="secondary"> · {group.memberIds.length} {group.memberIds.length===1?"fact":"facts"}</Text></div>
        {groups.length>1?<Select aria-label={`Merge batch ${index+1} into`} placeholder="Merge into another batch" style={{minWidth:210}}
          onChange={(target:string)=>mergeGroup(group.id,target)}
          options={groups.filter(item=>item.id!==group.id).map(item=>({value:item.id,label:`Merge into batch ${groups.indexOf(item)+1}`}))}/>:null}
      </div><List size="small" dataSource={facts.filter(fact=>group.memberIds.includes(fact.id))} renderItem={fact=><List.Item
        actions={[<Select key="move" aria-label={`Move ${fact.label}`} placeholder="Move or split"
          style={{minWidth:160}} onChange={(target:string)=>moveFact(fact.id,group.id,target)}
          options={[...groups.filter(item=>item.id!==group.id).map(item=>({value:item.id,label:`Move to batch ${groups.indexOf(item)+1}`})),
            {value:"new",label:"Split into new batch"}]}/>]}>
        <List.Item.Meta title={fact.label} description={fact.requiredParentFactIds.length?"Keep with its source parent":"Source fact"}/>
      </List.Item>}/>{facts.filter(fact=>group.memberIds.includes(fact.id)&&!fact.requiredParentFactIds.length&&
        (["crag","sector","wall","boulder","sport_route","multipitch_route","boulder_problem","pitch"].includes(fact.entityType)||
          (fact.entityType==="area"&&fact.namedParent)))
        .map(fact=>{const parent=group.parents.find(item=>item.factId===fact.id);return <Space key={fact.id} wrap className="full-width">
          <Text>{fact.label} parent in RockDB</Text><Input aria-label={`${fact.label} parent Catalog ID`} placeholder="Catalog entity UUID"
            style={{width:320}} value={parent?.catalogEntityId??""} onChange={event=>setParent(group.id,fact.id,{catalogEntityId:event.target.value.trim()})}/>
          <InputNumber aria-label={`${fact.label} parent version`} min={1} precision={0} placeholder="Version"
            value={parent?.catalogVersion||null} onChange={value=>setParent(group.id,fact.id,{catalogVersion:value===null?0:Number(value)})}/>
          <CatalogReferencePicker label={fact.label} entityType={fact.entityType} purpose="parent"
            onSelect={result=>setParent(group.id,fact.id,{catalogEntityId:result.id,catalogVersion:result.version})}/>
        </Space>})}
        <details><summary>Update existing Catalog facts</summary><Space direction="vertical" className="full-width">
          {facts.filter(fact=>group.memberIds.includes(fact.id)).map(fact=>{const target=group.targets.find(item=>item.factId===fact.id);
            return <Space key={fact.id} wrap><Text>{fact.label}</Text>
              <Input aria-label={`${fact.label} target Catalog ID`} placeholder="Existing entity UUID" style={{width:320}}
                value={target?.catalogEntityId??""} onChange={event=>setTarget(group.id,fact.id,{catalogEntityId:event.target.value.trim()})}/>
              <InputNumber aria-label={`${fact.label} target version`} min={1} precision={0} placeholder="Version"
                value={target?.baseCatalogVersion||null} onChange={value=>setTarget(group.id,fact.id,{baseCatalogVersion:value===null?0:Number(value)})}/>
              <CatalogReferencePicker label={fact.label} entityType={fact.entityType} purpose="target"
                onSelect={result=>setTarget(group.id,fact.id,{catalogEntityId:result.id,baseCatalogVersion:result.version})}/>
            </Space>})}
        </Space></details></div>)}
      <Button aria-label="Save groups and submit when ready" type="primary" loading={busy} disabled={Boolean(groupErrors.length)} onClick={()=>void save()}>Save groups and submit when ready</Button>
    </Space>
  </Card>;
}

export function SourceDetailScreen({sourceId,access,onBack,onOpenDocument,onCompareSource,selection,onSelectionChange}:{sourceId:string;access:WorkspaceAccess;
  onBack:()=>void;onOpenDocument:(documentId:string,pageId?:string)=>void;onCompareSource?:(documentId:string)=>void;selection:SourceSelection;onSelectionChange:(selection:SourceSelection)=>void}){
  const {message,modal}=App.useApp();const {documentId,cycleId,pageId,tab:view}=selection;
  const setView=(tab:"review"|"history")=>onSelectionChange({...selection,tab});
  const [snapshotPage,setSnapshotPage]=useState(1);
  const [detail,setDetail]=useState<SourceDetail>();const [loading,setLoading]=useState(true);const [revision,setRevision]=useState(0);
  const [loadError,setLoadError]=useState<string>();
  const [busy,setBusy]=useState(false);
  useEffect(()=>{let stopped=false;let timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{try{const value=await ingestApi.sourceDetail(sourceId,documentId,cycleId,(snapshotPage-1)*50);if(!stopped){setDetail(value);setLoading(false);setLoadError(undefined);timer=setTimeout(()=>void poll(),5000);}}
      catch(reason){if(!stopped){setLoading(false);setLoadError(err(reason));timer=setTimeout(()=>void poll(),30000);}}};
    void poll();return()=>{stopped=true;clearTimeout(timer);};
  },[sourceId,documentId,cycleId,snapshotPage,revision,message]);
  const reload=()=>setRevision(value=>value+1);
  const control=async(action:"suspend"|"continue"|"end")=>{
    if(!detail?.revision)return;
    setBusy(true);try{await ingestApi.sourceControl(sourceId,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,action});reload();}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  const retryCapture=async()=>{
    setBusy(true);try{await ingestApi.checkWebSource(sourceId);reload();}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  const remove=async()=>{
    setBusy(true);try{const current=await ingestApi.sourceDetail(sourceId);
      if(!current.revision)throw new Error("The current source revision is unavailable.");
      await ingestApi.removeSource(sourceId,{requestId:crypto.randomUUID(),expectedRevision:current.revision,confirmSourceId:sourceId});reload();}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  const retry=async(batchId:string)=>{
    if(!detail?.revision)return;
    setBusy(true);try{const result=await ingestApi.retrySourceBatch(sourceId,batchId,detail.revision);
      if(result.state==="failed")void message.error("Catalog submission failed again. The attempt is saved for retry.");
      else void message.success("Catalog submission succeeded");
      reload();}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  if(loading&&!detail)return <Spin/>;
  if(!detail)return <Space direction="vertical" className="full-width"><Button type="link" icon={<ArrowLeft size={16}/>} onClick={onBack}>Source queue</Button>
    <Alert type="error" message="Source detail is unavailable" description={loadError} action={<Button onClick={reload}>Retry</Button>}/></Space>;
  const web=detail.source.kind==="web";
  const historical=Boolean((detail.cycle&&detail.cycle.id!==detail.currentCycleId)||
    (web&&detail.source.currentDocumentId!==detail.source.documentId));
  const selectedSnapshot=detail.snapshots.find(snapshot=>snapshot.documentId===detail.source.documentId);
  const awaitingAiReview=!detail.topo&&(["queued","processing"].includes(detail.cycle?.runStatus??"")||
    (web&&detail.source.snapshotStatus!=="completed")||!detail.pages.some(page=>page.runtimeReview?.state==="succeeded"));
  const activeView=detail.pages.length?view??"review":"history";
  return <Space direction="vertical" size="large" className="full-width">
    <Button type="link" icon={<ArrowLeft size={16}/>} onClick={onBack}>Source queue</Button>
    {loadError?<Alert type="error" message="Source detail could not be refreshed" description={loadError}
      action={<Button onClick={reload}>Retry</Button>}/>:null}
    <div className="page-heading"><div><Text className="eyebrow">{web?"MONITORED URL":"FILE SOURCE"}</Text><Title level={2}>{detail.source.displayName??(web?"Snapshot history":"Processing history")}</Title></div>
      <Space><Button icon={<RefreshCw size={16}/>} onClick={reload}>Refresh</Button>
        {detail.source.documentId?<Button onClick={()=>onOpenDocument(detail.source.documentId!)}>
          {historical&&detail.cycle?.id!==detail.currentCycleId?"Review current topo records":"Review topo records"}</Button>:null}
        {onCompareSource&&access.review&&detail.source.documentId&&!detail.retired&&!detail.purgeReceipt&&!historical?
          <Button disabled={detail.cycle?.runStatus!=="completed"} onClick={()=>onCompareSource(detail.source.documentId!)}>Compare source editions</Button>:null}
        {access.configure&&!detail.retired?<Button danger disabled={busy} onClick={()=>modal.confirm({title:web?"Retire URL?":"Remove source?",
          content:web?"Future checks will stop. Unsubmitted work will be abandoned and live storage purged. Existing RockDB receipts remain.":
            "Unsubmitted work will be abandoned and live storage purged. Existing RockDB receipts remain.",
          okText:web?"Retire URL":"Remove source",okButtonProps:{danger:true},onOk:remove})}>{web?"Retire URL":"Remove source"}</Button>:null}</Space></div>
    {detail.retired?<Alert type="warning" message={detail.purgeReceipt?"Source removed":"Source removal in progress"}/>:null}
    {detail.purgeReceipt&&!detail.retired?<Alert type="success" message="Live storage purged" description="The source receipt, cycle history, and Catalog submission receipts remain."/>:null}
    {web&&!detail.retired&&!detail.purgeReceipt?<WebCaptureControls key={sourceId} sourceId={sourceId} access={access} onCaptureQueued={reload}/>:null}
    {web&&detail.source.documentId?<Alert type={detail.source.snapshotStatus==="completed"?"info":"warning"}
      message={`${detail.source.documentId===detail.source.currentDocumentId?"Latest":"Retained"} snapshot · ${detail.source.snapshotStatus==="completed"?"Capture complete":`${friendly(detail.source.snapshotStatus??"unknown")} capture`}`}
      description={<Space direction="vertical" size={2}>
        {selectedSnapshot?<Text>{date(selectedSnapshot.capturedAt)}{selectedSnapshot.archiveSha256?` · SHA-256 ${selectedSnapshot.archiveSha256.slice(0,12)}…`:""}</Text>:null}
        <Text>{detail.ingestion?`${detail.ingestion.completedPages}${detail.ingestion.totalPages==null?"":`/${detail.ingestion.totalPages}`} pages read and stored. `:""}
          Review and export approval are separate steps.</Text>
        <Text>Page findings and review decisions below belong to this snapshot. Select another capture in Snapshot history to inspect its results.</Text>
      </Space>}/>:null}
    <SourceWorkflow detail={detail} historical={historical} onReview={()=>setView("review")} onHistory={()=>setView("history")}
      onOpenTopo={()=>onOpenDocument(detail.source.documentId!)}/>
    {web?<Card title="Snapshot history" extra={documentId?<Button onClick={()=>onSelectionChange({})}>Latest snapshot</Button>:null}>
      <List dataSource={detail.snapshots} locale={{emptyText:"No changed snapshots captured yet"}} renderItem={snapshot=>{
        const discarded=["snapshot_discarded","maintenance_discarded","maintenance_discard_pending"].includes(snapshot.purgeReason??"");
        return <List.Item
        className={snapshot.documentId===detail.source.documentId?"source-selected-snapshot":""}
        actions={discarded?[]:[<Button key="open" onClick={()=>onSelectionChange({documentId:snapshot.documentId??undefined})} disabled={!snapshot.documentId}>Open snapshot</Button>]}>
      <List.Item.Meta title={date(snapshot.capturedAt)} description={<Space wrap><Tag>{discarded?"Discarded · audit record":snapshot.status==="completed"?"Capture complete":`${friendly(snapshot.status)} capture`}</Tag>{snapshot.purgeReason?<Text>{snapshot.purgeReason==="maintenance_discard_pending"?"Cleanup queued": "Storage purged · receipt retained"}</Text>:null}
        {snapshot.archiveSha256?<Text type="secondary">SHA-256 {snapshot.archiveSha256.slice(0,12)}…</Text>:null}</Space>}/></List.Item>}}/>
      {detail.snapshotTotal>50?<Pagination current={snapshotPage} pageSize={50} total={detail.snapshotTotal}
        showSizeChanger={false} onChange={setSnapshotPage}/>:null}</Card>:null}
    {detail.cycles.length>1?<Card size="small" title="Processing cycles"><Select aria-label="Processing cycle" style={{minWidth:300}}
      value={detail.cycle?.id} onChange={value=>onSelectionChange({documentId,cycleId:value})}
      options={detail.cycles.map((cycle,index)=>({value:cycle.id,
        label:`${index===0?"Current cycle":"Earlier cycle"} · ${date(cycle.createdAt)} · ${friendly(cycle.state)}`}))}/></Card>:null}
    {detail.cycle?<><Card title="Processing cycle" extra={<Text type="secondary">Started {date(detail.cycle.createdAt)}</Text>}><Space wrap><Tag color={detail.cycle.state==="active"?"blue":"orange"}>{friendly(detail.cycle.state)}</Tag>
      <Text type="secondary">Ingestion {friendly(detail.cycle.runStatus)}{detail.cycle.runStatus==="completed"?" · review and approval have separate status":""}</Text>
      {access.operate&&detail.cycle.state!=="ended"&&!detail.retired&&!historical?<>
        {detail.cycle.state==="active"?<Button disabled={busy} onClick={()=>void control("suspend")}>{web?"Suspend monitoring and processing":"Suspend processing"}</Button>:
          <Button disabled={busy} onClick={()=>void control("continue")}>{web?"Continue monitoring":"Continue processing"}</Button>}
        <Button danger disabled={busy} onClick={()=>modal.confirm({title:web?"Discard this snapshot cycle?":"End this cycle?",content:"Its history remains available. A later run creates a new cycle.",okText:web?"Discard this snapshot cycle":"End this cycle",okButtonProps:{danger:true},onOk:()=>control("end")})}>{web?"Discard this snapshot cycle":"End this cycle"}</Button>
      </>:null}</Space></Card>
      {web&&detail.cycle.state==="ended"&&access.operate&&!detail.retired&&!historical?<Card size="small" title="Monitoring">
        <Space><Tag>{friendly(detail.source.monitorState??"active")}</Tag><Button disabled={busy}
          onClick={()=>void control(detail.source.monitorState==="paused"?"continue":"suspend")}>
          {detail.source.monitorState==="paused"?"Continue monitoring":"Suspend monitoring and processing"}</Button></Space>
      </Card>:null}
      {detail.topo?<Card title="Topo extraction and review"><Space direction="vertical" className="full-width">
        <Space wrap><Tag color={detail.topo.state==="completed"?"green":"orange"}>{friendly(detail.topo.state)}</Tag>
          <Text>{detail.topo.recordCount} records · {detail.topo.routeRows} source route rows</Text>
          <Text>{detail.topo.issueCount} unresolved topo issues</Text><Tag>{detail.topo.reviewStatus==="approved"?"Immutable export approved":"Export approval pending"}</Tag></Space>
        {detail.topo.job?<><Progress percent={Math.round(100*detail.topo.job.completedPages/Math.max(1,detail.topo.job.totalPages))}/>
          <Text>{detail.topo.job.completedPages}/{detail.topo.job.totalPages} model pages · {friendly(detail.topo.job.state)}</Text>
          {detail.topo.job.errorCode?<Alert type="error" message="Topo extraction failed" description={detail.topo.job.errorCode}/>:null}</>:null}
        {detail.topo.reviewStatus==="approved"?<Text>Topo export approval is complete.</Text>:null}
      </Space></Card>:null}
      <RockdbSourceStatus detail={detail}/>
      {!awaitingAiReview?<CatalogProposalReview key={`${detail.source.documentId}:${detail.cycle.id}`} detail={detail} sourceId={sourceId} access={access}
        reload={reload} onInspectPage={pageId=>{setView("review");onSelectionChange({...selection,pageId});}}/>:null}
      {!detail.topo&&!detail.copyReady&&!historical&&detail.cycle.runStatus==="completed"&&detail.cycle.state!=="ended"?<Alert type="info" message="Copying prepared source to RockDB" description="Catalog page approval starts after RockDB verifies the source hash and size. Topo export review uses the retained original source."/>:null}
      {!detail.topo&&!awaitingAiReview&&operatorReviewBlockers(detail).length?<Alert type="warning" message="Review needs attention" description={operatorReviewBlockers(detail).join("; ")}/>:null}
      {!detail.pages.length?<Alert type={!historical&&detail.cycle.runStatus==="failed"?"error":"info"}
        message={historical?"Historical cycle":detail.cycle.runStatus==="failed"?"No source pages were produced":"Source pages are still being prepared"}
        description={historical?"This retained cycle shows its recorded processing history. Select the current cycle to review current source pages.":
          "The processing history below shows the latest parser and agent events."}/>:null}
      {detail.pages.length?<div className="source-detail-tabs" role="group" aria-label="Source detail view">
        <Button type={activeView==="review"?"primary":"default"} onClick={()=>setView("review")}>{awaitingAiReview?"Extracted pages":"Review pages"} <Tag>{awaitingAiReview?`${detail.pages.length} available`:
          `${detail.pages.filter(page=>detail.topo?page.topoReview?.visualStatus!=="verified":page.decision==="pending").length} pending`}</Tag></Button>
        <Button type={activeView==="history"?"primary":"default"} onClick={()=>setView("history")}>Processing history</Button></div>:null}
      {activeView==="review"&&detail.pages.length?<PageReview detail={detail} sourceId={sourceId} reload={reload} access={access} readOnly={historical}
        initialPageId={pageId} onPageChange={pageId=>onSelectionChange({...selection,pageId})}
        onOpenTopo={pageId=>onOpenDocument(detail.source.documentId!,pageId)}/>:null}
      {activeView==="review"&&!detail.topo&&access.operate&&access.review&&!historical&&detail.cycle.state==="active"&&detail.pages.length&&
        detail.cycle.runStatus==="completed"&&!detail.readiness?.processing&&!detail.workflowBlockers.length&&!detail.batches.length?<GroupEditor
        key={`${detail.cycle.id}:${detail.grouping?.revision??0}:${detail.pages.map(page=>page.proposedOutputSha256).join(":")}`}
        detail={detail} sourceId={sourceId} reload={reload}/>:null}
      {detail.batches.length?<Card title="Catalog batches"><List dataSource={detail.batches} renderItem={batch=><List.Item actions={access.review&&
        !detail.retired&&detail.cycle?.state==="active"&&batch.succeeded<batch.total?[<Button key="retry" disabled={busy} onClick={()=>void retry(batch.id)}>Retry submission</Button>]:[]}>
        <List.Item.Meta title={batch.succeeded===batch.total?"Submitted to RockDB":"Submission needs attention"}
          description={`${batch.succeeded} of ${batch.total} proposals submitted · ${batch.id}`}/></List.Item>}/></Card>:null}
      {activeView==="history"?<CycleTimeline events={detail.timeline}/>:null}
    </>:<><Alert type={detail.workflowBlockers.length?"error":"info"}
      message={detail.workflowBlockers.length?"Capture needs attention":web?"Waiting for the first captured snapshot":"Preparing this file"}
      description={detail.workflowBlockers.length?detail.workflowBlockers.join("; "):undefined}/>
      {web&&detail.source.latestCheckStatus==="failed"&&access.operate&&!detail.retired?
        <Button loading={busy} onClick={()=>void retryCapture()}>Retry capture</Button>:null}
      {web&&access.operate&&!detail.retired?<Card title="Monitoring controls"><Space>
        <Tag>{friendly(detail.source.monitorState??"active")}</Tag>
        <Button disabled={busy} onClick={()=>void control(detail.source.monitorState==="paused"?"continue":"suspend")}>
          {detail.source.monitorState==="paused"?"Continue monitoring":"Suspend monitoring and processing"}</Button>
      </Space></Card>:null}<CycleTimeline events={detail.timeline}/></>}
  </Space>;
}

export function SourceSettings({access}:{access:WorkspaceAccess}){
  const {message}=App.useApp();const [status,setStatus]=useState<SourceSettingsStatus>();const [auth,setAuth]=useState<CodexAuthStatus>();const [busy,setBusy]=useState(false);
  const [loadError,setLoadError]=useState<string>();
  const reload=useCallback(async()=>{try{
    const [nextStatus,nextAuth]=await Promise.all([ingestApi.sourceSettings(),
      access.configure?ingestApi.codexAuth():Promise.resolve(undefined)]);
    setStatus(nextStatus);setAuth(nextAuth);setLoadError(undefined);
  }catch(reason){setLoadError(err(reason));}},[access.configure]);
  useEffect(()=>{void reload();const timer=setInterval(()=>void reload(),5000);return()=>clearInterval(timer);},[reload]);
  const start=async()=>{setBusy(true);try{await ingestApi.startCodexLogin();await reload();}catch(reason){void message.error(err(reason));}finally{setBusy(false);}};
  const cancel=async()=>{if(!auth?.session)return;setBusy(true);try{await ingestApi.cancelCodexLogin(auth.session.id);await reload();}catch(reason){void message.error(err(reason));}finally{setBusy(false);}};
  return <Space direction="vertical" className="full-width" size="large">
    <div className="page-heading"><div><Text className="eyebrow">ROCKINGEST</Text><Title level={2}>Settings</Title></div><Button icon={<RefreshCw size={16}/>} onClick={()=>void reload()}>Refresh</Button></div>
    {loadError?<Alert type="error" message="Settings could not be loaded" description={loadError}
      action={<Button onClick={()=>void reload()}>Retry</Button>}/>:null}
    <Card title={<Space><Settings2 size={17}/> Codex account</Space>}>
      <Descriptions column={1}><Descriptions.Item label="Readiness"><Tag color={status?.readiness.status==="ready"?"green":"orange"}>{status?.readiness.status??"Checking"}</Tag></Descriptions.Item>
        <Descriptions.Item label="Installed account">{status?.installed?.accountFingerprint??
          (status?.readiness.status==="ready"?"Commissioned subscription ready":"No verified account information")}</Descriptions.Item>
        {access.configure?<Descriptions.Item label="Login state">{auth?.session?.status??"Idle"}</Descriptions.Item>:null}</Descriptions>
      {auth?.session?.status==="awaiting_user"&&auth.session.verificationUri?<Alert type="info" message="Finish ChatGPT device login" description={<Space direction="vertical"><a href={auth.session.verificationUri} target="_blank" rel="noreferrer">Open login page</a><Text copyable>{auth.session.userCode}</Text></Space>}/>:null}
      {auth?.session?.errorCode?<Alert type="error" message={auth.session.errorCode}/>:null}
      {access.configure?<Space style={{marginTop:16}}><Button type="primary" loading={busy} disabled={!auth?.canStart} onClick={()=>void start()}>Change ChatGPT account</Button>
        {auth?.session&&["queued","running","awaiting_user"].includes(auth.session.status)?<Button loading={busy} onClick={()=>void cancel()}>Cancel login</Button>:null}</Space>:null}
    </Card>
  </Space>;
}
