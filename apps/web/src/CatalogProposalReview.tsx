import { Alert, App, Button, Card, Checkbox, Empty, Image, Input, Modal, Pagination, Select, Space, Spin, Tag, Typography } from "antd";
import { useEffect, useState } from "react";
import { ingestApi, type CatalogSearchResult, type ReviewProposal, type SourceDetail, type Visibility, type WorkspaceAccess } from "./api.js";
import { CatalogReferencePicker } from "./CatalogReferencePicker.js";
import { buildCatalogSelection, catalogMappingRule, supportedEntityType } from "./catalogMapping.js";
import { proposalBelongsToSource, sourceAllowsCatalogReview, sourceAllowsProposalStamp } from "./catalogReferences.js";

const errorText=(reason:unknown)=>reason instanceof Error?reason.message:"The request failed.";

export function CatalogProposalReview({detail,sourceId,access,reload,onInspectPage,pageId}:{detail:SourceDetail;sourceId:string;
  access:WorkspaceAccess;reload:()=>void;onInspectPage:(pageId:string)=>void;pageId?:string|undefined}){
  const {modal}=App.useApp();
  const [open,setOpen]=useState(false),[loading,setLoading]=useState(false),[busy,setBusy]=useState(false);
  const [proposals,setProposals]=useState<ReviewProposal[]>([]),[selectedId,setSelectedId]=useState<string>();
  const [page,setPage]=useState(1),[total,setTotal]=useState(0),[refresh,setRefresh]=useState(0);
  const [error,setError]=useState<string>(),[notice,setNotice]=useState<string>(),[checked,setChecked]=useState(false);
  const [feedback,setFeedback]=useState(""),[visibility,setVisibility]=useState<Visibility>("MEMBERS");
  const [parent,setParent]=useState<CatalogSearchResult>(),[target,setTarget]=useState<CatalogSearchResult>();
  const [submittedIds,setSubmittedIds]=useState<Set<string>>(()=>new Set());
  const facts=detail.pages.filter(item=>!pageId||item.id===pageId).flatMap(item=>[...item.facts,...item.unresolvedFacts]);
  const [factId,setFactId]=useState<string>();
  const selectedFactId=pageId?(facts.some(fact=>fact.id===factId)?factId:facts[0]?.id):undefined;
  const proposal=proposals.find(item=>item.id===selectedId)??proposals[0];
  const candidateCount=new Set(facts.map(fact=>fact.id)).size;
  const allowed=sourceAllowsCatalogReview(detail);
  const stampAllowed=sourceAllowsProposalStamp(detail);
  useEffect(()=>{
    if(!open||!detail.source.documentId||pageId&&!selectedFactId)return;
    let cancelled=false;setLoading(true);setError(undefined);
    void ingestApi.proposals({status:"all",query:selectedFactId??"",limit:20,offset:(page-1)*20,sourceDocumentId:detail.source.documentId})
      .then(result=>{if(!cancelled){setProposals(result.proposals.filter(item=>proposalBelongsToSource(detail,item)&&
        (!selectedFactId||item.candidateId===selectedFactId)));setTotal(result.pagination.total);}})
      .catch(reason=>{if(!cancelled){setProposals([]);setError(errorText(reason));}})
      .finally(()=>{if(!cancelled)setLoading(false);});
    return()=>{cancelled=true;};
  },[open,detail.source.documentId,detail.cycle?.id,detail.revision,page,refresh,selectedFactId,pageId]);
  useEffect(()=>{setChecked(false);setFeedback("");setParent(undefined);setTarget(undefined);setVisibility("MEMBERS");setNotice(undefined);},[proposal?.id]);
  const current=async(submission=false)=>{
    const latest=await ingestApi.sourceDetail(sourceId,detail.source.documentId??undefined,detail.cycle?.id);
    if(!proposal||!(submission?sourceAllowsCatalogReview(latest):sourceAllowsProposalStamp(latest))||latest.cycle?.id!==detail.cycle?.id||!proposalBelongsToSource(latest,proposal))
      throw new Error("This source review has changed. Close the review, refresh the source, and inspect the current evidence.");
  };
  const stamp=async(action:"approve"|"refuse",refusalAction?:"abort"|"send_back_to_campaign")=>{
    if(!proposal)return;setBusy(true);setError(undefined);setNotice(undefined);
    try{
      await current();
      const result=await ingestApi.finalize(proposal.id,{action,...(refusalAction?{refusalAction}:{}),
        ...(action==="refuse"&&feedback.trim()?{refusalPrompt:feedback.trim()}:{})});
      setNotice(result.action==="approve"&&result.result.status==="blocked"?
        "Final Stamp blocked. Inspect the recorded safety reasons; this proposal cannot be submitted.":"Final Stamp recorded for this proposal only.");
      setChecked(false);setRefresh(value=>value+1);reload();
    }catch(reason){setError(errorText(reason));reload();}finally{setBusy(false);}
  };
  const submit=async()=>{
    if(!proposal||!supportedEntityType(proposal.candidate.entityType))return;
    setBusy(true);setError(undefined);setNotice(undefined);
    try{
      await current(true);
      const selection=buildCatalogSelection(proposal.candidate.entityType,{visibility,...(parent?{parent}:{}),...(target?{target}:{})});
      const receipt=await ingestApi.submit(proposal.id,selection);
      setSubmittedIds(ids=>new Set([...ids,proposal.id]));
      setNotice(`Proposal ${receipt.centralProposalId} recorded by RockDB (${receipt.centralState}). The submission receipt records RockDB's response.`);
      setRefresh(value=>value+1);reload();
    }catch(reason){setError(errorText(reason));}finally{setBusy(false);}
  };
  const rule=proposal&&supportedEntityType(proposal.candidate.entityType)?catalogMappingRule(proposal.candidate.entityType):undefined;
  const submitted=Boolean(proposal?.submissionReceipt)||Boolean(proposal&&submittedIds.has(proposal.id));
  const finalized=proposal?.status==="applied"&&["approved","edited"].includes(proposal.appliedDecision??"");
  const sourcePage=detail.pages.find(item=>item.id===proposal?.candidate.sourcePageId);
  return <Card title={pageId?"Human proposal review":"Proposal Final Stamps"}><Space direction="vertical" className="full-width">
    <Typography.Text>Each Final Stamp applies to one proposal. Approving or refusing it does not approve the other proposals in this source.</Typography.Text>
    <Typography.Text>{candidateCount?`${candidateCount} source-bound RockDB candidates`:
      "This source has no RockDB candidate identities. Topo export review remains available in its workspace."}</Typography.Text>
    {!allowed&&candidateCount?<Typography.Text type="secondary">{detail.batches.length?
      "This cycle already has sealed RockDB batches. Inspect or retry their retained receipts below.":
      "Submission waits for the verified RockDB source copy. Final Stamps are recorded in Rockingest per proposal."}</Typography.Text>:null}
    <Button disabled={!access.review||!candidateCount} onClick={()=>{setOpen(true);setPage(1);setRefresh(value=>value+1);}}>{pageId?"Review this page":"Review proposals"}</Button>
  </Space>
    <Modal title="Review source-bound RockDB proposal" open={open} width={960} destroyOnHidden
      onCancel={()=>{if(!busy)setOpen(false);}} maskClosable={!busy} closable={!busy}
      footer={<Button disabled={busy} onClick={()=>setOpen(false)}>Close review</Button>}>
      <Space direction="vertical" className="full-width" size="middle">
        {error?<Alert type="error" message="RockDB action needs attention" description={error} action={<Button disabled={busy} onClick={()=>setRefresh(value=>value+1)}>Reload proposals</Button>}/>:null}
        {notice?<Alert type={notice.startsWith("Final Stamp blocked")?"warning":"success"} message={notice}/>:null}
        {pageId?<Select aria-label="Fact to review" value={selectedFactId} className="full-width" disabled={busy}
          onChange={id=>{setFactId(id);setSelectedId(undefined);setProposals([]);setPage(1);setChecked(false);}}
          options={facts.map(fact=>({value:fact.id,label:fact.displayName??`Unnamed ${fact.entityType.replaceAll("_"," ")}`}))}/>:null}
        {loading?<Spin/>:proposals.length?<>
          <Select aria-label="RockDB proposal" className="full-width" value={proposal?.id} disabled={busy}
            onChange={setSelectedId} options={proposals.map(item=>({value:item.id,label:`${item.candidate.displayName??item.candidate.entityType} · ${item.status}`}))}/>
          {proposal?<>
            <Space wrap><Typography.Text strong>{proposal.candidate.displayName??proposal.candidate.entityType}</Typography.Text>
              <Tag>{proposal.status}</Tag><Tag>{proposal.riskClass} risk</Tag><Tag>Decision: {proposal.appliedDecision??proposal.requestedDecision}</Tag></Space>
            <Typography.Paragraph>{proposal.rationale}</Typography.Paragraph>
            {sourcePage?<><Typography.Text>Source page {sourcePage.pageNumber}</Typography.Text>
              {sourcePage.imageUrl?<Image src={sourcePage.imageUrl} alt={`RockDB evidence page ${sourcePage.pageNumber}`} width="100%"/>:null}
              <details><summary>Source page text</summary><Typography.Paragraph className="source-text">{sourcePage.text}</Typography.Paragraph></details>
              <Button disabled={busy} onClick={()=>{setOpen(false);onInspectPage(sourcePage.id);}}>Inspect this source page</Button></>:null}
            <details open><summary>Proposed decision and source citations</summary><pre className="source-fact-json">{JSON.stringify({
              decision:proposal.proposedDecision,payload:proposal.editedPayload??proposal.candidate.normalizedPayload,
              citations:proposal.candidate.sourceCitations,safety:proposal.safetyReport},null,2)}</pre></details>
            {proposal.status==="proposed"?<>
              <Checkbox checked={checked} disabled={busy||!stampAllowed} onChange={event=>setChecked(event.target.checked)}>I compared this decision and its citations with the source.</Checkbox>
              <Space wrap><Button aria-label="Record Final Stamp for this proposal" type="primary" loading={busy} disabled={!stampAllowed||!access.review||!checked} onClick={()=>void stamp("approve")}>Record Final Stamp for this proposal</Button>
                <Button danger disabled={busy||!stampAllowed||!access.review} onClick={()=>modal.confirm({title:"Refuse this proposal?",
                  content:"The refusal is recorded against this source candidate.",okText:"Refuse proposal",okButtonProps:{danger:true},onOk:()=>stamp("refuse","abort")})}>Refuse proposal</Button></Space>
              <Input.TextArea aria-label="RockDB review feedback" disabled={busy} value={feedback} maxLength={4000} onChange={event=>setFeedback(event.target.value)} placeholder="Describe the source correction or missing evidence"/>
              <Button disabled={busy||!stampAllowed||!access.review||!feedback.trim()} onClick={()=>void stamp("refuse","send_back_to_campaign")}>Send back with source feedback</Button>
            </>:null}
            {proposal.submissionReceipt?<Alert type="success" message="RockDB proposal receipt retained" description={<Space direction="vertical">
              <Typography.Text>Proposal {proposal.submissionReceipt.centralProposalId} · {proposal.submissionReceipt.centralState}</Typography.Text>
              <Typography.Text style={{overflowWrap:"anywhere"}}>Envelope SHA-256 {proposal.submissionReceipt.envelopeSha256}</Typography.Text>
              <Typography.Text>The submission receipt records RockDB's response.</Typography.Text></Space>}/>:null}
            {finalized&&!submitted?(rule?<>
              <Typography.Text strong>Prepare RockDB proposal</Typography.Text>
              <Select aria-label="RockDB proposal visibility" value={visibility} disabled={busy} onChange={setVisibility}
                options={["MEMBERS","PUBLIC","PRIVATE"].map(value=>({value,label:value.toLowerCase()}))}/>
              <Space wrap><CatalogReferencePicker label="Reviewed candidate" entityType={proposal.candidate.entityType} purpose="parent" onSelect={setParent} disabled={busy||!allowed}/>
                {parent?<><Typography.Text>{parent.name} · version {parent.version}</Typography.Text><Button disabled={busy} onClick={()=>setParent(undefined)}>Clear parent</Button></>:<Typography.Text>{rule.parentLabel}{rule.parentRequired?" required":" optional"}</Typography.Text>}</Space>
              <Space wrap><CatalogReferencePicker label="Reviewed candidate" entityType={proposal.candidate.entityType} purpose="target" onSelect={setTarget} disabled={busy||!allowed}/>
                {target?<><Typography.Text>{target.name} · version {target.version}</Typography.Text><Button disabled={busy} onClick={()=>setTarget(undefined)}>Create a new fact instead</Button></>:<Typography.Text>Create a new RockDB fact proposal</Typography.Text>}</Space>
              <Button aria-label="Seal and submit to RockDB" type="primary" loading={busy} disabled={!allowed||!access.submit||(rule.parentRequired&&!parent)} onClick={()=>modal.confirm({
                title:"Seal and submit this RockDB proposal?",content:`${proposal.candidate.displayName??proposal.candidate.entityType} · ${visibility.toLowerCase()} · ${target?`update ${target.name} at version ${target.version}`:"new fact"}${parent?` · parent ${parent.name}`:""}`,
                okText:"Submit proposal to RockDB",onOk:submit})}>Seal and submit to RockDB</Button>
            </>:<Alert type="info" message="This candidate kind cannot be submitted through the current proposal contract" description="Its source evidence is retained. Review and export topo records in the topo workspace."/>):null}
          </>:null}
        </>:<Empty description="No proposals on this page match the selected source cycle"/>}
        {total>20?<Pagination current={page} total={total} pageSize={20} showSizeChanger={false} disabled={busy} onChange={setPage}/>:null}
      </Space>
    </Modal>
  </Card>;
}
