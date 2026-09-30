import { Alert, App, Button, Card, Empty, Input, InputNumber, List, Progress, Select, Space, Spin, Switch, Tag, Typography } from "antd";
import {IssueCard} from "./ExceptionWorkspace.js";
import { Download, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { z } from "zod";
import { mutationJson, requestJson, type WorkspaceAccess } from "./api.js";

const {Text,Title,Paragraph}=Typography;
type Row=Record<string,any>;
const base="/api/workspace/v1";
const get=(path:string)=>requestJson(`${base}${path}`,z.record(z.any()));
const post=(path:string,body:unknown)=>mutationJson("POST",`${base}${path}`,z.record(z.any()),body);
const imageUrl=(pageId:string)=>`${base}/source-pages/${pageId}/image`;

function SourceValueEditor({value,onChange,name}:{value:any;onChange:(value:any)=>void;name:string}) {
  if(value&&typeof value==="object"&&!Array.isArray(value))return <Space direction="vertical" className="full-width">
    {Object.entries(value).map(([key,item])=><label key={key}><Text>{key}</Text><SourceValueEditor name={`${name} ${key}`}
      value={item} onChange={next=>onChange({...value,[key]:next})}/></label>)}
  </Space>;
  if(Array.isArray(value))return <Space direction="vertical" className="full-width">
    {value.map((item,index)=><SourceValueEditor key={index} name={`${name} ${index+1}`} value={item}
      onChange={next=>onChange(value.map((entry,i)=>i===index?next:entry))}/>)}
  </Space>;
  if(typeof value==="boolean")return <Switch aria-label={name} checked={value} onChange={onChange}/>;
  if(typeof value==="number")return <InputNumber aria-label={name} value={value} onChange={onChange}/>;
  return <Input aria-label={name} value={value??""} onChange={event=>onChange(event.target.value)}/>;
}

export function TopoWorkspace({id,access,initialPageId,onPageChange}:{id:string;access:WorkspaceAccess;initialPageId?:string|undefined;onPageChange?:(id:string)=>void}) {
  const {message,modal}=App.useApp();
  const [review,setReview]=useState<Row>();
  const [topo,setTopo]=useState<Row>();const [error,setError]=useState<string>();
  const [busy,setBusy]=useState(false);const [pageId,setPageId]=useState<string|undefined>(initialPageId);
  const [unitKey,setUnitKey]=useState<string>();
  const [correction,setCorrection]=useState<Row>();const [imageCorrection,setImageCorrection]=useState<Row>();
  const [pageNote,setPageNote]=useState("");
  const load=useCallback(async()=>{try{const [nextTopo,nextReview]=await Promise.all([
    get(`/documents/${id}/topo-records`),get(`/documents/${id}/review-workspace`)]);
    setTopo(nextTopo);setReview(nextReview);setError(undefined);}
    catch(reason){setError((reason as Error).message);}},[id]);
  useEffect(()=>{void load();},[load]);
  useEffect(()=>{const preparing=topo?.extractionReady===false||topo?.blockers?.some((blocker:string)=>blocker.startsWith("AI Extraction Review is incomplete"));
    if(!preparing&&(!topo?.job||!["queued","running","passes_complete","finalizing"].includes(topo.job.state)))return;
    const timer=setInterval(()=>void load(),preparing?30000:60000);return()=>clearInterval(timer);},[topo?.job?.state,topo?.extractionReady,load]);
  useEffect(()=>{if(!topo?.pages?.length)return;
    setPageId(current=>topo.pages.some((page:Row)=>page.id===current)?current:topo.pages[0].id);
  },[topo?.pages]);
  useEffect(()=>{if(initialPageId&&initialPageId!==pageId){setPageId(initialPageId);setUnitKey(undefined);
    setPageNote("");setCorrection(undefined);setImageCorrection(undefined);}},[initialPageId]);
  const selectPage=(selectedId:string)=>{
    setPageId(selectedId);setUnitKey(undefined);setPageNote("");setCorrection(undefined);setImageCorrection(undefined);
    onPageChange?.(selectedId);
  };
  const mutate=async(path:string,body:unknown,success:string):Promise<boolean>=>{setBusy(true);try{
    await post(`/documents/${id}/topo-records/${path}`,body);await load();void message.success(success);return true;
  }catch(reason){void message.error((reason as Error).message);return false;}finally{setBusy(false);}};
  const units:Row[]=(topo?.units??[]).filter((unit:Row)=>unit.pageId===pageId);
  const focused=units.find(unit=>unit.key===unitKey)??units[0];
  const focusedRecords:Row[]=(topo?.records??[]).filter((record:Row)=>record.sourceUnitKey===focused?.key);
  const selectedPage=(topo?.pages??[]).find((page:Row)=>page.id===pageId);
  const pageAssessments:Row[]=(topo?.imageAssessments??[]).filter((assessment:Row)=>assessment.pageId===pageId);
  const extracting=Boolean(topo?.job&&["queued","running","passes_complete","finalizing"].includes(topo.job.state));
  const visualCheck=(topo?.issues??[]).some((issue:Row)=>issue.pageId===pageId&&
    ["visual_verification_required","image_unresolved","image_assessment_contradiction",
      "uncited_image_label","image_region_unassessed","image_pass_disagreement",
      "model_image_region_mismatch"].includes(issue.code))||Boolean(imageCorrection);
  const beginCorrection=(issue:Row)=>{
    const record=(topo?.records??[]).find((item:Row)=>item.sourceUnitKey===issue.sourceUnitKey&&
      (issue.field?Object.hasOwn(item.fields,issue.field):true))??
      (topo?.records??[]).find((item:Row)=>issue.code==="page_needs_correction"&&
        (topo?.units??[]).some((unit:Row)=>unit.key===item.sourceUnitKey&&unit.pageId===issue.pageId)&&
        ["sport_route","multipitch_route","boulder_problem"].includes(item.kind));
    if(!record)return;
    const fieldName=issue.field&&Object.hasOwn(record.fields,issue.field)?issue.field:"name";
    selectPage(issue.pageId);setCorrection({issue,record,fieldName,sourceUnitKey:record.sourceUnitKey,
      value:record.fields[fieldName],reason:""});
  };
  if(error&&!topo)return <Alert type="error" message="Structured topo records unavailable" description={error}
    action={<Button onClick={()=>void load()}>Retry</Button>}/>;
  if(!topo)return <Spin/>;
  const extractionReady=topo.extractionReady??topo.pages.length>0;
  const startExtraction=()=>{
    const rebuild=()=>mutate("rebuild",{requestId:crypto.randomUUID()},"Source record extraction queued.");
    if(topo.revisionId)modal.confirm({title:"Rebuild topo records from this source?",
      content:"A new extraction needs its own review and approval. Existing approved downloads remain available.",
      okText:"Rebuild from source",onOk:async()=>{await rebuild();}});
    else void rebuild();
  };
  const attention=topo.exportReady?"This revision has its immutable approval. Earlier approved revisions remain in history below." :
    extracting?"No action needed while the model passes and independent census run. Job progress updates automatically." :
    !extractionReady?"Source preparation must finish with readable original pages and images before extraction can start." :
    topo.job?.state==="failed"?"Inspect the extraction failure and source blockers. Rebuild only after its cause is resolved." :
    !topo.revisionId?"Start extraction to build source-bound records and an independent census." :
    topo.ready?access.review?"All source and evidence blockers are clear. You can approve the optional topo archive. Record proposal Final Stamps in the source screen." :
      "A reviewer can approve this topo archive. Proposal Final Stamps are recorded individually in the source screen." :
    "Inspect every source page, its cited records and captured images. Record page checks and source-bound corrections until all blockers are clear.";
  const work=[
    {label:"Source pages",state:extractionReady?"Complete":topo.pages.length?"Needs attention":"Running",
      detail:extractionReady?`${topo.pages.length} pages and original images ready`:topo.pages.length?
        `${topo.pages.length} pages present · source readiness blocked`:"Reading and storing original pages and images"},
    {label:"Topo model passes",state:topo.job?.state==="failed"?"Needs attention":extracting?"Running":
      topo.revisionId?"Complete":"Waiting",detail:topo.job?
      `${topo.job.completedPages??0}/${topo.job.totalPages??0} pages · ${topo.job.state}`:
      extractionReady?"Ready to start":"Starts after the complete source is available"},
    {label:"Evidence checks",state:extracting?"Waiting":topo.ready?"Complete":topo.revisionId?"Needs attention":"Waiting",
      detail:extracting?"Waiting for the current model revision":topo.revisionId?
        `${topo.blockers.length} blockers · ${topo.issues?.length??0} structured issues`:
      "Starts when the model revision is available"},
    {label:"Topo archive approval",state:topo.exportReady?"Complete":topo.ready?"Ready":"Waiting",
      detail:topo.exportReady?"Immutable approval recorded":
      topo.ready?"Ready for a human decision":"Waits for source and evidence checks"}
  ];
  return <Space direction="vertical" size="large" className="full-width">
    <div className="page-heading"><div><Text className="eyebrow">SOURCE RECORD REVIEW</Text><Title level={2}>Structured topo records</Title></div>
      <Space><Button icon={<RefreshCw size={16}/>} onClick={()=>void load()}>Refresh</Button>
        {access.operate?<Button loading={busy} disabled={extracting||!extractionReady} onClick={startExtraction}>
          {topo.revisionId||topo.job?"Rebuild from source":"Start extraction"}</Button>:null}</Space></div>
    {error?<Alert type="error" message={error}/>:null}
    <Card title="Topo record work" className="source-workflow"><Space direction="vertical" className="full-width" size="middle">
      <Text type="secondary">Review the original image and cited facts for each page below. Record required image checks beside the image. Proposal Final Stamps are recorded individually through Review this page on the source screen.</Text>
      <div className="source-activity-grid">{work.map(item=><div className="source-activity" key={item.label}>
        <Space wrap><Text strong>{item.label}</Text><Tag color={item.state==="Complete"?"green":item.state==="Running"?"blue":item.state==="Needs attention"?"orange":item.state==="Ready"?"cyan":"default"}>{item.state}</Tag></Space>
        <Text>{item.detail}</Text>
      </div>)}</div>
      <Paragraph className="source-next-action"><Text strong>Your attention: </Text>{attention}</Paragraph>
      {topo.exportReady||access.review&&topo.ready&&topo.reviewStatus!=="approved"?<Space wrap>
        {topo.exportReady?<Button icon={<Download size={16}/>} href={`${base}/documents/${id}/topo-export`}>
          Download approved records</Button>:null}
        {access.review&&topo.ready&&topo.reviewStatus!=="approved"?<Button type="primary" loading={busy}
          onClick={()=>void mutate("approve",{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
            reviewSetSha256:topo.reviewSetSha256},"Immutable source records approved.")}>
          Approve topo archive</Button>:null}
      </Space>:null}
    </Space></Card>
    <Space wrap>{topo.receipt?<><Tag>{topo.receipt.counts?.routeRows??0} source route rows</Tag>
      <Tag>{topo.receipt.counts?.verifiedRoutes??0} verified routes</Tag></>:null}
      <Tag>{topo.records.length} records</Tag><Tag color={topo.ready?"green":"orange"}>
        {topo.exportReady?"Approved export ready":extracting?"Extraction in progress":topo.ready?"Ready for approval":
          topo.revisionId?"Needs source review":extractionReady?"Extraction not started":"Source preparation in progress"}</Tag>
      {topo.revisionId?<Tag>{topo.exportReady?"Human approved":topo.reviewStatus==="approved"?
        "Approved revision · current source check blocked":"Review pending"}</Tag>:null}</Space>
    {topo.job?<Card size="small" title={`Extraction job · ${topo.job.state}`}>
      <Progress percent={Math.round(100*(topo.job.completedPages??0)/Math.max(1,topo.job.totalPages??1))}/>
      <Text>{topo.job.completedPages}/{topo.job.totalPages} pages · attempt {topo.job.attemptCount}</Text>
      {topo.job.errorCode?<Alert type="error" message={topo.job.errorCode}/>:null}</Card>:null}
    {topo.blockers.length?<Alert type="warning" message={`${topo.blockers.length} readiness blockers`}
      description={<List size="small" dataSource={topo.blockers.slice(0,50)} renderItem={(blocker:string)=><List.Item>{blocker}</List.Item>}/>}/>:null}
    {review?.issues?.some((issue:Row)=>issue.kind==="finding")?<Card title="AI Extraction Review findings">
      <Paragraph>Compare these findings with the original page. Keep the extracted value or record a source-bound correction. Your decision is separate from the AI assessment.</Paragraph>
      <List dataSource={review.issues.filter((issue:Row)=>issue.kind==="finding"&&(!pageId||issue.pageId===pageId))}
        locale={{emptyText:"No AI findings on the selected page"}} renderItem={(issue:Row)=><List.Item>
          <IssueCard key={`${issue.id}:${issue.revision}`} issue={issue} view={review} onChanged={load}
            onFocus={()=>{if(issue.pageId)selectPage(issue.pageId);}} canReview={access.review}/>
        </List.Item>}/>
    </Card>:null}
    <Card title="Original page image" extra={selectedPage?<a href={imageUrl(selectedPage.id)} target="_blank" rel="noreferrer">Open full image</a>:null}>
      <Space direction="vertical" className="full-width">
        <Select aria-label="Source page" value={pageId??null} style={{minWidth:220}}
          options={topo.pages.map((page:Row)=>({value:page.id,label:`Page ${page.pageNumber}`}))}
          onChange={selectPage}/>
        {selectedPage?<img src={imageUrl(selectedPage.id)} alt={`Immutable source page ${selectedPage.pageNumber}`}
          style={{maxWidth:"100%",maxHeight:"75vh",objectFit:"contain",objectPosition:"left top"}}/>:
          <Empty description="Pages appear after source ingestion"/>}
        {access.review&&visualCheck?<Space direction="vertical" className="full-width">
          <Text>Compare every printed route and field on this page with the original image.</Text>
          <Input.TextArea aria-label="Page image review note" value={pageNote} rows={2} maxLength={4000}
            onChange={event=>setPageNote(event.target.value)}/>
          <Space><Button disabled={!pageNote.trim()} loading={busy} onClick={()=>void mutate(
            `pages/${pageId}/visual-check`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
              sourceEvidenceSha256:topo.sourceEvidenceSha256,decision:"verified",note:pageNote.trim()},
            "Page image check recorded.").then(done=>{if(done)setPageNote("");})}>Verified against image</Button>
            <Button disabled={!pageNote.trim()} loading={busy} onClick={()=>void mutate(
              `pages/${pageId}/visual-check`,{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
                sourceEvidenceSha256:topo.sourceEvidenceSha256,decision:"needs_correction",note:pageNote.trim()},
              "Page discrepancy recorded.").then(done=>{if(done)setPageNote("");})}>Needs correction</Button></Space>
        </Space>:null}
      </Space>
    </Card>
    {topo.sourceKind==="web_snapshot"&&pageAssessments.length?<Card title="Captured image assessments"><List size="small"
      header={<Text type="secondary">Open each original asset and match its SHA-256 before reviewing labels. Region numbers on the overview image may differ from this list.</Text>}
      pagination={{pageSize:10}} dataSource={pageAssessments} renderItem={(assessment:Row)=>{
        const region=(selectedPage?.imageRegions??[]).find((item:Row)=>item.regionKey===assessment.regionKey);
        return <List.Item actions={access.review&&assessment.decision==="no_route_labels"&&
          !assessment.humanCorrectionId&&region?.sourceAssetSha256?[<Button key="challenge" onClick={()=>
            setImageCorrection({issue:{pageId:assessment.pageId,field:assessment.regionKey,
              sha256:assessment.sha256},decision:"unlinked_labels",labelsText:"",reason:""})}>
              Correct visible labels</Button>]:[]}>
          <Space direction="vertical"><Text>Region {assessment.regionKey} · {assessment.decision}
            {assessment.humanCorrectionId?" · reviewed":""}</Text>
            <Text>{assessment.labels?.length?`Recorded labels: ${assessment.labels.join(", ")}`:
              "No labels listed in this assessment"}</Text>
            {region?.sourceAssetSha256?<Text code copyable>{region.sourceAssetSha256}</Text>:null}
            {(region?.assetIds??[]).map((assetId:string,index:number)=><a key={assetId} target="_blank"
              rel="noreferrer" href={`${base}/evidence/assets/${assetId}/image`}>
                Open captured asset{index>0?` tile ${index+1}`:""}</a>)}
          </Space></List.Item>;
      }}/></Card>:null}
    {topo.issues?.length?<Card title={`Structured issues (${topo.issues.length})`}><List size="small"
      pagination={{pageSize:20}} dataSource={topo.issues} renderItem={(issue:Row)=><List.Item
      actions={access.review&&["image_unresolved","image_assessment_contradiction","uncited_image_label",
        "image_region_unassessed","image_pass_disagreement","model_image_region_mismatch"].includes(issue.code)?[<Button key="image" onClick={()=>{
          selectPage(issue.pageId);setImageCorrection({issue,decision:undefined,labelsText:"",reason:""});
        }}>Assess image</Button>]:access.review&&issue.sourceUnitKey||access.review&&issue.code==="page_needs_correction"?
        [<Button key="correct" onClick={()=>beginCorrection(issue)}>Correct from source</Button>]:[]}>
        <Space direction="vertical"><Text code>{issue.code} · {topo.pages.find((page:Row)=>page.id===issue.pageId)?.pageNumber??"?"}</Text>
          <Text>{issue.message}</Text></Space></List.Item>}/></Card>:null}
    {correction?<Card title={`Correct ${correction.issue.code}`}><Space direction="vertical" className="full-width">
      <Paragraph copyable>{topo.units.find((unit:Row)=>unit.key===correction.sourceUnitKey)?.rawText}</Paragraph>
      {correction.issue.code==="page_needs_correction"?<Select aria-label="Field to correct" value={correction.fieldName}
        options={Object.keys(correction.record.fields).map(key=>({value:key,label:key}))}
        onChange={fieldName=>setCorrection({...correction,fieldName,value:correction.record.fields[fieldName]})}/>:null}
      <SourceValueEditor name={correction.fieldName} value={correction.value}
        onChange={value=>setCorrection({...correction,value})}/>
      <Input.TextArea aria-label="Correction reason" value={correction.reason} maxLength={4000}
        onChange={event=>setCorrection({...correction,reason:event.target.value})}/>
      <Space><Button type="primary" loading={busy} disabled={!correction.reason.trim()} onClick={()=>void mutate(
        "issues/resolve",{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
          sourceEvidenceSha256:topo.sourceEvidenceSha256,issueSha256:correction.issue.sha256,
          recordKey:correction.record.key,fieldName:correction.fieldName,correctedValue:correction.value,
          citedSourceUnitKey:correction.sourceUnitKey,reason:correction.reason.trim()},
        "Source-bound correction recorded.").then(done=>{if(done)setCorrection(undefined);})}>Append correction</Button>
        <Button onClick={()=>setCorrection(undefined)}>Cancel</Button></Space>
    </Space></Card>:null}
    {imageCorrection?<Card title={`Assess image region ${imageCorrection.issue.field}`}><Space direction="vertical" className="full-width">
      <Text>Inspect the full source image. Printed diagram numbers alone do not establish routes.</Text>
      {(selectedPage?.imageRegions??[]).find((region:Row)=>region.regionKey===imageCorrection.issue.field)?.assetIds
        ?.map((assetId:string,index:number)=><a key={assetId} target="_blank" rel="noreferrer"
          href={`${base}/evidence/assets/${assetId}/image`}>Open captured asset{index>0?` tile ${index+1}`:""}</a>)}
      <Select aria-label="Image assessment" value={imageCorrection.decision} placeholder="Choose after inspecting the source image"
        options={[{value:"no_route_labels",label:"No route labels"},{value:"cited_labels",label:"Cited route labels"},
          ...(topo.sourceKind==="web_snapshot"?[{value:"unlinked_labels",label:"Visible labels without a unique row citation"}]:[])]}
        onChange={decision=>setImageCorrection({...imageCorrection,decision})}/>
      {["cited_labels","unlinked_labels"].includes(imageCorrection.decision)?<Input aria-label="Visible image labels, comma separated" value={imageCorrection.labelsText}
        onChange={event=>setImageCorrection({...imageCorrection,labelsText:event.target.value})}/>:null}
      <Input.TextArea aria-label="Image assessment reason" value={imageCorrection.reason} maxLength={4000}
        onChange={event=>setImageCorrection({...imageCorrection,reason:event.target.value})}/>
      <Space><Button type="primary" loading={busy} disabled={!imageCorrection.decision||!imageCorrection.reason.trim()||
        ["cited_labels","unlinked_labels"].includes(imageCorrection.decision)&&!imageCorrection.labelsText.trim()||
        imageCorrection.decision==="unlinked_labels"&&!(selectedPage?.imageRegions??[])
          .find((region:Row)=>region.regionKey===imageCorrection.issue.field)?.sourceAssetSha256}
        onClick={()=>void mutate("images/resolve",{requestId:crypto.randomUUID(),revisionId:topo.revisionId,
          sourceEvidenceSha256:topo.sourceEvidenceSha256,issueSha256:imageCorrection.issue.sha256,
          pageId:imageCorrection.issue.pageId,regionKey:imageCorrection.issue.field,
          decision:imageCorrection.decision,
          ...(imageCorrection.decision==="unlinked_labels"?{sourceAssetSha256:(selectedPage?.imageRegions??[])
            .find((region:Row)=>region.regionKey===imageCorrection.issue.field)?.sourceAssetSha256}:{}),
          labels:["cited_labels","unlinked_labels"].includes(imageCorrection.decision)?
            imageCorrection.labelsText.split(",").map((value:string)=>value.trim()).filter(Boolean):[],
          reason:imageCorrection.reason.trim()},"Image assessment recorded.").then(done=>{if(done)setImageCorrection(undefined);})}>
          Append image assessment</Button><Button onClick={()=>setImageCorrection(undefined)}>Cancel</Button></Space>
    </Space></Card>:null}
    {topo.units.length?<Card title="Source units and cited records"><div className="topo-record-workspace">
      <section aria-label="Source units"><List size="small" pagination={{pageSize:20}} dataSource={units}
        renderItem={(unit:Row)=><List.Item><Button type="link" onClick={()=>setUnitKey(unit.key)}>
          {unit.kind} · {unit.rawText?.slice(0,100)||"Image region"}</Button></List.Item>}/></section>
      <section aria-label="Structured records"><Text strong>Records for selected source unit</Text>
        {focused?<Paragraph copyable>{focused.rawText||JSON.stringify(focused.locator)}</Paragraph>:
          <Empty description="Select a source unit"/>}
        <List size="small" dataSource={focusedRecords} renderItem={(record:Row)=><List.Item>
          <Space direction="vertical"><Tag>{record.kind}</Tag>
            <pre className="source-fact-json">{JSON.stringify({fields:record.fields,citations:record.citations},null,2)}</pre>
          </Space></List.Item>}/></section></div></Card>:null}
    {topo.approvedRevisions?.length?<Card title="Approved immutable revisions"><List size="small"
      dataSource={topo.approvedRevisions} renderItem={(revision:Row)=><List.Item
        actions={[<Button key="download" type="link"
          href={`${base}/documents/${id}/topo-export/${revision.revisionId}`}>Download</Button>]}>
        <Text code>{String(revision.artifactSha256).slice(0,16)}</Text></List.Item>}/></Card>:null}
  </Space>;
}
