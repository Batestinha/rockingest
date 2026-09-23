import { Alert, App, Button, Card, Checkbox, Descriptions, Empty, Image, Input, InputNumber, List, Modal, Pagination, Select, Space, Spin, Tag, Timeline, Typography } from "antd";
import { ArrowLeft, FilePlus2, Globe2, RefreshCw, Settings2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ingestApi, uploadDocument, type CodexAuthStatus, type SourceDetail, type SourceQueueItem, type SourceSettingsStatus, type WorkspaceAccess } from "./api.js";

const { Text, Title, Paragraph } = Typography;
type Staged = { id:string;kind:"file"|"url";label:string;selected:boolean;file?:File;url?:string;result?:string|undefined;error?:string|undefined };
const friendly = (value:string) => value.replaceAll("_"," ").replace(/^./u,letter=>letter.toUpperCase());
const date = (value:string) => new Intl.DateTimeFormat(undefined,{dateStyle:"medium",timeStyle:"short"}).format(new Date(value));
const err = (reason:unknown) => reason instanceof Error ? reason.message : "The request failed.";

function AddSources({onFinished}:{onFinished:()=>void}) {
  const {message}=App.useApp();
  const [staged,setStaged]=useState<Staged[]>([]);
  const [urlText,setUrlText]=useState("");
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
    const selected=staged.filter(item=>item.selected);
    for(const item of selected){
      setStaged(items=>items.map(current=>current.id===item.id?{...current,result:"Starting",error:undefined}:current));
      try{
        if(item.kind==="file"&&item.file){
          const result=await uploadDocument(item.file);
          setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:false,result:`Queued capture ${result.capture.id}`}:current));
        }else if(item.url){
          const result=await ingestApi.createWebSource({startUrl:item.url});
          setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:false,result:`Monitoring ${result.webSource.id}`}:current));
        }
      }catch(reason){
        setStaged(items=>items.map(current=>current.id===item.id?{...current,result:undefined,error:err(reason)}:current));
      }
    }
    setBusy(false);onFinished();
    void message.info(`Processed ${selected.length} selected source${selected.length===1?"":"s"}.`);
  };
  return <Card title="Add sources">
    <Space direction="vertical" className="full-width" size="middle">
      <Space wrap align="start">
        <label className="source-file-picker"><FilePlus2 size={16}/> Choose files<input type="file" multiple accept=".pdf,.docx,.zip,.png,.jpg,.jpeg,.webp,.tif,.tiff,.bmp" onChange={event=>{addFiles(event.target.files);event.target.value="";}} /></label>
        <div style={{minWidth:280,flex:1}}><Input.TextArea aria-label="URLs to monitor" placeholder="Paste one URL per line" rows={2} value={urlText} onChange={event=>setUrlText(event.target.value)}/><Button icon={<Globe2 size={15}/>} onClick={addUrls} disabled={!urlText.trim()}>Add URLs</Button></div>
      </Space>
      {staged.length?<List size="small" dataSource={staged} renderItem={item=><List.Item actions={[<Button key="remove" type="link" disabled={busy} onClick={()=>setStaged(items=>items.filter(current=>current.id!==item.id))}>Remove</Button>]}>
        <Checkbox checked={item.selected} disabled={busy} onChange={event=>setStaged(items=>items.map(current=>current.id===item.id?{...current,selected:event.target.checked}:current))} />
        <Space direction="vertical" size={0} style={{flex:1,marginLeft:12,minWidth:0}}><Text ellipsis>{item.label}</Text>
          {item.result?<Text type="success">{item.result}</Text>:null}{item.error?<Text type="danger">{item.error}</Text>:null}
        </Space><Tag>{item.kind==="file"?"File":"URL"}</Tag>
      </List.Item>}/>:null}
      <Button type="primary" loading={busy} disabled={!staged.some(item=>item.selected)} onClick={()=>void begin()}>Begin ingestion</Button>
    </Space>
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
  useEffect(()=>{
    let stopped=false;let timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{
      try{const result=await ingestApi.sourceQueue(q,status,30,(page-1)*30);
        if(!stopped){setItems(result.items);setTotal(result.total);setLoading(false);timer=setTimeout(()=>void poll(),result.pollAfterMs);}}
      catch(reason){if(!stopped){setLoading(false);void message.error(err(reason));timer=setTimeout(()=>void poll(),30000);}}
    };
    void poll();return()=>{stopped=true;clearTimeout(timer);};
  },[q,status,page,revision,message]);
  return <Space direction="vertical" size="large" className="full-width">
    <div className="page-heading"><div><Text className="eyebrow">ROCKINGEST</Text><Title level={2}>Source queue</Title></div>
      <Button icon={<RefreshCw size={16}/>} onClick={()=>setRevision(value=>value+1)}>Refresh</Button></div>
    {access.operate?<AddSources onFinished={()=>setRevision(value=>value+1)}/>:null}
    <GlobalControls access={access}/>
    <Card title="Sources" extra={<Space wrap><Input.Search aria-label="Search sources" placeholder="Search sources" allowClear value={q} onChange={event=>{setQ(event.target.value);setPage(1);}}/>
      <Select aria-label="Status filter" value={status} style={{width:160}} onChange={value=>{setStatus(value);setPage(1);}} options={["all","processing","review","completed","suspended","ended","failed","removed"].map(value=>({value,label:friendly(value)}))}/></Space>}>
      <List loading={loading} dataSource={items} locale={{emptyText:"No sources match this filter."}}
        renderItem={item=><List.Item extra={<Button onClick={()=>onOpen(item.sourceId)}>Open source</Button>}>
          <List.Item.Meta title={<Space><Text strong>{item.displayName}</Text><Tag>{item.sourceKind==="file"?"File":"URL"}</Tag></Space>}
            description={<Space wrap><Tag color={item.status==="failed"?"red":item.status==="review"?"gold":item.status==="completed"?"green":"blue"}>{friendly(item.status)}</Tag>
              {item.sourceKind==="web"?<Text>{item.snapshotCount} snapshots · {friendly(item.monitorState??"active")} monitoring</Text>:
                <Text>{item.cycleState?friendly(item.cycleState)+" cycle":"Preparing"}</Text>}
              <Text type="secondary">{date(item.createdAt)}</Text></Space>}/>
        </List.Item>}/>
      {total>30?<Pagination current={page} pageSize={30} total={total} showSizeChanger={false} onChange={setPage}/>:null}
    </Card>
  </Space>;
}

function PageReview({detail,sourceId,reload,access,readOnly}:{detail:SourceDetail;sourceId:string;reload:()=>void;access:WorkspaceAccess;readOnly:boolean}){
  const {message}=App.useApp();const [feedback,setFeedback]=useState<Record<string,string>>({});
  const [busy,setBusy]=useState<string>();
  const decide=async(page:SourceDetail["pages"][number],decision:"approved"|"sent_back")=>{
    if(!detail.revision)return;
    setBusy(page.id);
    try{const result=await ingestApi.pageDecision(sourceId,page.id,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,
      evidenceSha256:page.evidenceSha256,proposedOutputSha256:page.proposedOutputSha256,decision,
      ...(decision==="sent_back"?{feedbackPrompt:feedback[page.id]!.trim()}: {})});
      reload();
      if(result.publication?.state==="failed")
        void message.error(`Page approved. Catalog submission needs attention (${result.publication.code??"failed"}).`);
      else if(result.publication?.state==="waiting"&&result.publication.blockers?.length)
        void message.warning(`Page approved. ${result.publication.blockers.join("; ")}`);
      else void message.success(decision==="approved"?"Page approved":"Feedback recorded");}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(undefined);}
  };
  return <Space direction="vertical" className="full-width" size="large">
    {detail.pages.map(page=><Card key={page.id} title={`Page ${page.pageNumber}`} extra={<Tag color={page.decision==="approved"?"green":page.decision==="sent_back"?"orange":"default"}>{friendly(page.decision)}</Tag>}>
      <div className="source-page-review">
        <div><Image src={page.imageUrl} alt={`Source page ${page.pageNumber}`} style={{maxHeight:560,objectFit:"contain"}}/>
          <Paragraph className="source-text">{page.text||"No extracted text."}</Paragraph></div>
        <div><Title level={5}>Proposed facts and citations</Title>
          {page.facts.length?<List size="small" dataSource={page.facts} renderItem={fact=><List.Item>
            <Space direction="vertical" className="full-width" size={4}><Text strong>{fact.displayName??fact.entityType}</Text><Tag>{friendly(fact.entityType)}</Tag>
              <pre className="source-fact-json">{JSON.stringify(fact.payload,null,2)}</pre>
              <Text type="secondary">Citations</Text><pre className="source-fact-json">{JSON.stringify(fact.citations,null,2)}</pre>
            </Space></List.Item>}/>:<Empty description="No facts proposed for this page"/>}
          {access.review&&!readOnly&&detail.cycle?.state==="active"&&detail.copyReady&&!detail.batches.length?<Space direction="vertical" className="full-width">
            <Button type="primary" loading={busy===page.id} onClick={()=>void decide(page,"approved")}>Approve page</Button>
            <Input.TextArea aria-label={`Feedback for page ${page.pageNumber}`} value={feedback[page.id]??""} onChange={event=>setFeedback(value=>({...value,[page.id]:event.target.value}))} placeholder="Describe what Codex should correct, with the evidence on this page." rows={3}/>
            <Button disabled={!feedback[page.id]?.trim()} loading={busy===page.id} onClick={()=>void decide(page,"sent_back")}>Send back with feedback</Button>
          </Space>:null}
        </div>
      </div>
    </Card>)}
  </Space>;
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
    if(!detail.revision)return;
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
  return <Card title="Fact groups" extra={<Text type="secondary">Every fact and its source parent must stay in one complete group.</Text>}>
    <Space direction="vertical" className="full-width">
      {groups.map((group,index)=><div key={group.id}><Space wrap className="full-width"><Text strong>Batch {index+1}</Text>
        <Select mode="multiple" style={{minWidth:280,flex:1}} aria-label={`Facts in batch ${index+1}`} value={group.memberIds}
          options={facts.map(fact=>({value:fact.id,label:fact.label}))}
          onChange={memberIds=>setGroups(items=>items.map(current=>current.id===group.id?{...current,memberIds}:current))}/>
        <Button disabled={groups.length===1} onClick={()=>setGroups(items=>items.filter(current=>current.id!==group.id))}>Remove batch</Button>
      </Space>{facts.filter(fact=>group.memberIds.includes(fact.id)&&!fact.requiredParentFactIds.length&&
        (["crag","sector","wall","boulder","sport_route","multipitch_route","boulder_problem","pitch"].includes(fact.entityType)||
          (fact.entityType==="area"&&fact.namedParent)))
        .map(fact=>{const parent=group.parents.find(item=>item.factId===fact.id);return <Space key={fact.id} wrap className="full-width">
          <Text>{fact.label} parent in RockDB</Text><Input aria-label={`${fact.label} parent Catalog ID`} placeholder="Catalog entity UUID"
            style={{width:320}} value={parent?.catalogEntityId??""} onChange={event=>setParent(group.id,fact.id,{catalogEntityId:event.target.value.trim()})}/>
          <InputNumber aria-label={`${fact.label} parent version`} min={1} precision={0} placeholder="Version"
            value={parent?.catalogVersion||null} onChange={value=>setParent(group.id,fact.id,{catalogVersion:value===null?0:Number(value)})}/>
        </Space>})}
        <details><summary>Update existing Catalog facts</summary><Space direction="vertical" className="full-width">
          {facts.filter(fact=>group.memberIds.includes(fact.id)).map(fact=>{const target=group.targets.find(item=>item.factId===fact.id);
            return <Space key={fact.id} wrap><Text>{fact.label}</Text>
              <Input aria-label={`${fact.label} target Catalog ID`} placeholder="Existing entity UUID" style={{width:320}}
                value={target?.catalogEntityId??""} onChange={event=>setTarget(group.id,fact.id,{catalogEntityId:event.target.value.trim()})}/>
              <InputNumber aria-label={`${fact.label} target version`} min={1} precision={0} placeholder="Version"
                value={target?.baseCatalogVersion||null} onChange={value=>setTarget(group.id,fact.id,{baseCatalogVersion:value===null?0:Number(value)})}/>
            </Space>})}
        </Space></details></div>)}
      <Space><Button onClick={()=>setGroups(items=>[...items,{id:crypto.randomUUID(),memberIds:[],parents:[],targets:[]}])}>Add batch</Button>
        <Button type="primary" loading={busy} onClick={()=>void save()}>Save groups</Button></Space>
    </Space>
  </Card>;
}

export function SourceDetailScreen({sourceId,access,onBack}:{sourceId:string;access:WorkspaceAccess;onBack:()=>void}){
  const {message,modal}=App.useApp();const [documentId,setDocumentId]=useState<string>();const [cycleId,setCycleId]=useState<string>();
  const [snapshotPage,setSnapshotPage]=useState(1);
  const [detail,setDetail]=useState<SourceDetail>();const [loading,setLoading]=useState(true);const [revision,setRevision]=useState(0);
  const [busy,setBusy]=useState(false);
  useEffect(()=>{let stopped=false;let timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{try{const value=await ingestApi.sourceDetail(sourceId,documentId,cycleId,(snapshotPage-1)*50);if(!stopped){setDetail(value);setLoading(false);timer=setTimeout(()=>void poll(),5000);}}
      catch(reason){if(!stopped){setLoading(false);void message.error(err(reason));timer=setTimeout(()=>void poll(),30000);}}};
    void poll();return()=>{stopped=true;clearTimeout(timer);};
  },[sourceId,documentId,cycleId,snapshotPage,revision,message]);
  const reload=()=>setRevision(value=>value+1);
  const control=async(action:"suspend"|"continue"|"end")=>{
    if(!detail?.revision)return;
    setBusy(true);try{await ingestApi.sourceControl(sourceId,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,action});reload();}
    catch(reason){void message.error(err(reason));reload();}finally{setBusy(false);}
  };
  const remove=async()=>{
    if(!detail?.revision)return;
    setBusy(true);try{await ingestApi.removeSource(sourceId,{requestId:crypto.randomUUID(),expectedRevision:detail.revision,confirmSourceId:sourceId});reload();}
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
  if(!detail)return <Alert type="error" message="Source detail is unavailable" action={<Button onClick={reload}>Retry</Button>}/>;
  const web=detail.source.kind==="web";
  const historical=Boolean((detail.cycle&&detail.cycle.id!==detail.currentCycleId)||
    (web&&detail.source.currentDocumentId!==detail.source.documentId));
  return <Space direction="vertical" size="large" className="full-width">
    <Button type="link" icon={<ArrowLeft size={16}/>} onClick={onBack}>Source queue</Button>
    <div className="page-heading"><div><Text className="eyebrow">{web?"MONITORED URL":"FILE SOURCE"}</Text><Title level={2}>{web?"Snapshot history":"Processing history"}</Title></div>
      <Space><Button icon={<RefreshCw size={16}/>} onClick={reload}>Refresh</Button>
        {access.configure&&!detail.retired?<Button danger disabled={busy} onClick={()=>modal.confirm({title:web?"Retire URL?":"Remove source?",
          content:web?"Future checks will stop. Unsubmitted work will be abandoned and live storage purged. Existing RockDB receipts remain.":
            "Unsubmitted work will be abandoned and live storage purged. Existing RockDB receipts remain.",
          okText:web?"Retire URL":"Remove source",okButtonProps:{danger:true},onOk:remove})}>{web?"Retire URL":"Remove source"}</Button>:null}</Space></div>
    {detail.retired?<Alert type="warning" message={detail.purgeReceipt?"Source removed":"Source removal in progress"}/>:null}
    {web?<Card title="Snapshots"><List dataSource={detail.snapshots} renderItem={snapshot=><List.Item actions={[<Button key="open" onClick={()=>{setDocumentId(snapshot.documentId??undefined);setCycleId(undefined);}} disabled={!snapshot.documentId}>Open snapshot</Button>]}>
      <List.Item.Meta title={date(snapshot.capturedAt)} description={<Space><Tag>{snapshot.status}</Tag>{snapshot.purgeReason?<Text>Storage purged</Text>:null}</Space>}/></List.Item>}/>
      {detail.snapshotTotal>50?<Pagination current={snapshotPage} pageSize={50} total={detail.snapshotTotal}
        showSizeChanger={false} onChange={setSnapshotPage}/>:null}</Card>:null}
    {detail.cycles.length>1?<Card size="small" title="Processing cycles"><Select aria-label="Processing cycle" style={{minWidth:300}}
      value={detail.cycle?.id} onChange={value=>setCycleId(value)}
      options={detail.cycles.map((cycle,index)=>({value:cycle.id,
        label:`${index===0?"Current cycle":"Earlier cycle"} · ${date(cycle.createdAt)} · ${friendly(cycle.state)}`}))}/></Card>:null}
    {detail.cycle?<><Card title="Cycle controls"><Space wrap><Tag color={detail.cycle.state==="active"?"blue":"orange"}>{friendly(detail.cycle.state)}</Tag>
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
      {!detail.copyReady&&!historical&&detail.cycle.state!=="ended"?<Alert type="info" message="Copying prepared source to RockDB" description="Page approval starts after RockDB verifies the source hash and size."/>:null}
      {detail.workflowBlockers.length?<Alert type="warning" message="Review needs attention" description={detail.workflowBlockers.join("; ")}/>:null}
      {detail.pages.length?<PageReview detail={detail} sourceId={sourceId} reload={reload} access={access} readOnly={historical}/>:null}
      {access.operate&&access.review&&!historical&&detail.cycle.state==="active"&&detail.pages.length&&!detail.batches.length?<GroupEditor
        key={`${detail.cycle.id}:${detail.grouping?.revision??0}:${detail.pages.map(page=>page.proposedOutputSha256).join(":")}`}
        detail={detail} sourceId={sourceId} reload={reload}/>:null}
      {detail.batches.length?<Card title="Catalog batches"><List dataSource={detail.batches} renderItem={batch=><List.Item actions={access.review&&
        !detail.retired&&detail.cycle?.state==="active"&&batch.succeeded<batch.total?[<Button key="retry" disabled={busy} onClick={()=>void retry(batch.id)}>Retry submission</Button>]:[]}>
        {batch.succeeded} of {batch.total} proposals submitted · {batch.id}</List.Item>}/></Card>:null}
      <Card title="Cycle timeline"><Timeline items={detail.timeline.map(event=>({children:<Space direction="vertical" size={0}><Text strong>{friendly(event.kind)} · {date(event.at)}</Text><pre className="source-fact-json">{JSON.stringify(event.details,null,2)}</pre></Space>}))}/></Card>
    </>:<><Alert type="info" message={web?"Waiting for the first captured snapshot":"Preparing this file"}/>
      {web&&access.operate&&!detail.retired?<Card title="Monitoring controls"><Space>
        <Tag>{friendly(detail.source.monitorState??"active")}</Tag>
        <Button disabled={busy} onClick={()=>void control(detail.source.monitorState==="paused"?"continue":"suspend")}>
          {detail.source.monitorState==="paused"?"Continue monitoring":"Suspend monitoring and processing"}</Button>
      </Space></Card>:null}</>}
  </Space>;
}

export function SourceSettings({access}:{access:WorkspaceAccess}){
  const {message}=App.useApp();const [status,setStatus]=useState<SourceSettingsStatus>();const [auth,setAuth]=useState<CodexAuthStatus>();const [busy,setBusy]=useState(false);
  const reload=useCallback(async()=>{try{
    const [nextStatus,nextAuth]=await Promise.all([ingestApi.sourceSettings(),
      access.configure?ingestApi.codexAuth():Promise.resolve(undefined)]);
    setStatus(nextStatus);setAuth(nextAuth);
  }catch(reason){void message.error(err(reason));}},[access.configure,message]);
  useEffect(()=>{void reload();const timer=setInterval(()=>void reload(),5000);return()=>clearInterval(timer);},[reload]);
  const start=async()=>{setBusy(true);try{await ingestApi.startCodexLogin();await reload();}catch(reason){void message.error(err(reason));}finally{setBusy(false);}};
  const cancel=async()=>{if(!auth?.session)return;setBusy(true);try{await ingestApi.cancelCodexLogin(auth.session.id);await reload();}catch(reason){void message.error(err(reason));}finally{setBusy(false);}};
  return <Space direction="vertical" className="full-width" size="large">
    <div className="page-heading"><div><Text className="eyebrow">ROCKINGEST</Text><Title level={2}>Settings</Title></div><Button icon={<RefreshCw size={16}/>} onClick={()=>void reload()}>Refresh</Button></div>
    <Card title={<Space><Settings2 size={17}/> Codex account</Space>}>
      <Descriptions column={1}><Descriptions.Item label="Readiness"><Tag color={status?.readiness.status==="ready"?"green":"orange"}>{status?.readiness.status??"Checking"}</Tag></Descriptions.Item>
        <Descriptions.Item label="Installed account">{status?.installed?.accountFingerprint??"No account installed"}</Descriptions.Item>
        {access.configure?<Descriptions.Item label="Login state">{auth?.session?.status??"Idle"}</Descriptions.Item>:null}</Descriptions>
      {auth?.session?.status==="awaiting_user"&&auth.session.verificationUri?<Alert type="info" message="Finish ChatGPT device login" description={<Space direction="vertical"><a href={auth.session.verificationUri} target="_blank" rel="noreferrer">Open login page</a><Text copyable>{auth.session.userCode}</Text></Space>}/>:null}
      {auth?.session?.errorCode?<Alert type="error" message={auth.session.errorCode}/>:null}
      {access.configure?<Space style={{marginTop:16}}><Button type="primary" loading={busy} disabled={!auth?.canStart} onClick={()=>void start()}>Change ChatGPT account</Button>
        {auth?.session&&["queued","running","awaiting_user"].includes(auth.session.status)?<Button loading={busy} onClick={()=>void cancel()}>Cancel login</Button>:null}</Space>:null}
    </Card>
  </Space>;
}
