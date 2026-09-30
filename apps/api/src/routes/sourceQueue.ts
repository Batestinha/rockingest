import type { FastifyInstance, FastifyRequest, FastifyReply } from "fastify";
import { z } from "zod";
import { pool } from "../db.js";
import { evidenceHash, evidenceOperation, EvidenceReviewError, type EvidenceClient } from "../evidenceReviewStore.js";
import { documentSource, loadReviewWorkspace, lockDocument } from "../documentReview.js";
import { evidenceActor, evidenceHandler } from "./reconciliation.js";
import { authorizeWorkspaceRequest, type WorkspacePermission } from "../workspaceAuthorization.js";
import type { TopomareBrowserUpstream } from "../topomareBrowser.js";
import { pageEvidenceSha256, proposedOutputSha256 } from "../sourcePageReview.js";
import { defaultSourceGroups, GroupConfigurationSchema, inferLocalParent, sealSourceGroup,
  sourceGroupBlockers, type SourceFact } from "../sourceGroupPublication.js";
import { SubjectCatalogClient } from "../subjectCatalogClient.js";
import { randomUUID } from "node:crypto";
import type { TopomareBrowserRequestContext } from "../topomareBrowser.js";
import { createHash } from "node:crypto";
import { canonicalJson } from "../rockdb-contract/canonical-json.js";
import type { WorkspaceActor } from "../workspaceAuthorization.js";
import { submitSealedGroup, type SourceGroupBatch } from "../sourceGroupSubmission.js";
import {sourceTopoProjection} from '../topoQueueProjection.js';
import {sourceRuntimeJobs,enqueueSourceRuntimeRetry,reviewFailureMessage} from '../sourceRuntimeRetry.js';
import {availableWebSnapshotSql} from '../webSnapshotDisposition.js';
import { CoalescedJsonReader } from '../coalescedJsonReader.js';

type Row = Record<string, any>;
const Id = z.string().uuid();
const Hash = z.string().regex(/^[a-f0-9]{64}$/);
const Params = z.object({ id: Id }).strict();
const PageParams = z.object({ id: Id, pageId: Id }).strict();
const ListQuery = z.object({ q: z.string().trim().max(200).default(""),
  status: z.enum(["all","processing","needs_attention","review","completed","suspended","ended","failed","removed"]).default("all"),
  limit: z.coerce.number().int().min(1).max(100).default(30),
  offset: z.coerce.number().int().nonnegative().default(0) }).strict();
const DetailQuery = z.object({ documentId: Id.optional(),cycleId:Id.optional(),
  snapshotOffset:z.coerce.number().int().nonnegative().default(0),
  snapshotLimit:z.coerce.number().int().min(1).max(100).default(50) }).strict();
const ControlInput = z.object({ requestId: Id, expectedRevision: Hash,
  action: z.enum(["suspend","continue","end"]) }).strict();
const PageDecisionInput = z.object({ requestId: Id, expectedRevision: Hash,
  evidenceSha256: Hash, proposedOutputSha256: Hash,
  decision: z.enum(["approved","sent_back"]), feedbackPrompt: z.string().trim().min(1).max(4000).optional()
}).strict().superRefine((value,context)=>{
  if((value.decision==="sent_back") !== Boolean(value.feedbackPrompt))
    context.addIssue({code:"custom",message:"Sending a page back requires feedback"});
});
const GroupInput = z.object({ requestId: Id, expectedRevision: Hash,
  groups: z.array(GroupConfigurationSchema).max(1000)
}).strict();
const GlobalInput = z.object({ requestId: Id, expectedRevision: z.number().int().nonnegative(),
  action: z.enum(["suspend","continue","end_all"]) }).strict();
const RemoveInput = z.object({requestId:Id,expectedRevision:Hash,confirmSourceId:Id}).strict();
const RetryInput = z.object({requestId:Id,expectedRevision:Hash}).strict();
const RuntimeRetryInput=z.object({requestId:Id,expectedRevision:Hash,jobId:Id}).strict();

async function sourceIdentity(client: EvidenceClient, id: string): Promise<{kind:"file"|"web"; id:string; documentId:string|null;
  displayName:string;
  monitorState:string|null; snapshotStatus:string|null; latestCheckStatus:string|null; latestCheckError:string|null; preparation?:Row}> {
  const web=(await client.query(`SELECT s.id,s.display_name,s.monitoring_status,
    (SELECT source_document_id FROM web_snapshots sn WHERE web_source_id=s.id AND source_document_id IS NOT NULL
      AND ${availableWebSnapshotSql("sn")} ORDER BY captured_at DESC,id DESC LIMIT 1) AS document_id,
    (SELECT status FROM web_snapshots sn WHERE web_source_id=s.id AND source_document_id IS NOT NULL
      AND ${availableWebSnapshotSql("sn")} ORDER BY captured_at DESC,id DESC LIMIT 1) AS snapshot_status,
    (SELECT status FROM web_source_checks WHERE web_source_id=s.id ORDER BY created_at DESC,id DESC LIMIT 1) AS latest_check_status,
    (SELECT error_message FROM web_source_checks WHERE web_source_id=s.id ORDER BY created_at DESC,id DESC LIMIT 1) AS latest_check_error
    FROM web_sources s WHERE s.id=$1`,[id])).rows[0] as Row|undefined;
  if(web)return {kind:"web",id,displayName:String(web.display_name),documentId:web.document_id??null,monitorState:web.monitoring_status,
    snapshotStatus:web.snapshot_status??null,latestCheckStatus:web.latest_check_status??null,
    latestCheckError:web.latest_check_error??null};
  const file=(await client.query("SELECT id,original_filename FROM source_documents WHERE id=$1 AND source_kind='file_upload'",[id])).rows[0];
  if(file)return {kind:"file",id,displayName:String(file.original_filename),documentId:id,monitorState:null,snapshotStatus:null,
    latestCheckStatus:null,latestCheckError:null};
  const capture=(await client.query(`SELECT c.id,c.state,c.source_document_id,c.created_at,c.filename,
    (SELECT jsonb_build_object('phase',j.phase,'state',j.state,'errorCode',j.error_code)
      FROM capture_preparation_jobs j WHERE j.capture_id=c.id ORDER BY j.attempt DESC LIMIT 1) AS job
    FROM source_captures c WHERE c.id=$1 AND c.source_document_id IS NULL`,[id])).rows[0] as Row|undefined;
  if(capture)return {kind:"file",id,displayName:String(capture.filename),documentId:capture.source_document_id??null,monitorState:null,snapshotStatus:null,
    latestCheckStatus:null,latestCheckError:null,
    preparation:{state:capture.state,filename:capture.filename,job:capture.job,createdAt:capture.created_at}};
  throw new EvidenceReviewError(404,"source_not_found","Source does not exist");
}

async function currentCycle(client:EvidenceClient, documentId:string,requestedCycleId?:string):Promise<Row|null> {
  return (await client.query(`SELECT c.*,r.status AS run_status,r.next_page_number,r.page_count,r.checkpoint_at FROM source_cycles c
    JOIN ingestion_runs r ON r.id=c.id WHERE c.source_document_id=$1
      AND ($2::uuid IS NULL OR c.id=$2)
    ORDER BY c.created_at DESC,c.id DESC LIMIT 1`,[documentId,requestedCycleId??null])).rows[0]??null;
}

function pageProjection(view:Awaited<ReturnType<typeof loadReviewWorkspace>>) {
  const agentReview=(candidate:Row)=>{
    const decision=candidate.proposed_decision_json;
    if(!candidate.proposal_id||!decision||typeof decision!=="object"||typeof decision.decision!=="string")return null;
    return {status:String(candidate.proposal_status??"proposed"),decision:String(decision.decision),
      rationale:String(decision.rationale??""),checkedCitations:decision.checkedCitations===true,
      riskClass:String(decision.riskClass??"medium"),requiresHuman:decision.requiresHuman===true};
  };
  const publishable=new Set(view.members.filter(member=>member.publishable).map(member=>String(member.id)));
  const localPages=new Set(view.pages.map(page=>String(page.id)));
  const subjects=view.subjects.filter(subject=>publishable.has(String(subject.subjectId))).map(subject=>{
    const citations=subject.citations as Row[];
    const citedPages=new Set(citations.flatMap(citation=>{
      const id=citation.sourcePageId??citation.source_page_id??citation.sourceLocator?.sourcePageId;
      return typeof id==="string"&&localPages.has(id)?[id]:[];
    }));
    return {id:String(subject.subjectId),entityType:String(subject.payload.entityType??subject.subjectKind),
      displayName:typeof subject.payload.name==="string"?subject.payload.name:String(subject.subjectKind),
      payload:subject.payload,citations,proposalStatus:null,agentReview:null,requiredParentFactIds:subject.dependencies
        .map(dependency=>String(dependency.subjectId)).filter(id=>publishable.has(id)),citedPages};
  });
  const projected=view.pages.map((page:Row)=>{
    const facts=view.candidates.filter((candidate:Row)=>candidate.source_page_id===page.id&&publishable.has(String(candidate.id)))
      .map((candidate:Row)=>({id:candidate.id,entityType:candidate.entity_type,
        displayName:candidate.display_name,payload:candidate.effectivePayload??candidate.raw_payload,
        citations:candidate.source_citations,proposalStatus:candidate.proposal_status,agentReview:agentReview(candidate),
        requiredParentFactIds:[] as string[]}))
      .concat(subjects.filter(subject=>subject.citedPages.has(String(page.id))||
        (!subject.citedPages.size&&page.id===view.pages[0]?.id))
        .map(({citedPages:_citedPages,...subject})=>subject));
    const unresolvedFacts=view.candidates.filter((candidate:Row)=>candidate.source_page_id===page.id&&!publishable.has(String(candidate.id)))
      .map((candidate:Row)=>({id:String(candidate.id),entityType:String(candidate.entity_type),
        displayName:candidate.display_name??null,payload:candidate.effectivePayload??candidate.raw_payload,
        citations:candidate.source_citations,proposalStatus:candidate.proposal_status??null,
        agentReview:agentReview(candidate)}));
    const artifact=page.artifact&&typeof page.artifact==="object"&&!Array.isArray(page.artifact)
      ?page.artifact as Row:{};
    return {id:String(page.id),pageNumber:Number(page.pageNumber),sourceUrl:page.sourceUrl??null,text:String(page.text??""),
      imageUrl:page.imageStoragePath?`/api/workspace/v1/source-pages/${page.id}/image`:null,
      sourceTables:Array.isArray(artifact.tables)?artifact.tables:[],
      evidenceSha256:pageEvidenceSha256({pageNumber:Number(page.pageNumber),pageKey:page.pageKey,
        sourceUrl:page.sourceUrl,text:page.text,artifact:page.artifact,
        extractionVersion:page.extractionVersion}),
      proposedOutputSha256:proposedOutputSha256(facts),facts,unresolvedFacts,
      decision:"pending",feedbackPrompt:null as string|null,
      decisionActorId:null as string|null};
  });
  const all=[...new Map(projected.flatMap(page=>page.facts.map((fact:Row)=>[String(fact.id),fact] as const))).values()];
  for(const fact of all){
    const parent=inferLocalParent(fact as SourceFact,all as SourceFact[]);
    if(parent&&!fact.requiredParentFactIds.includes(parent))fact.requiredParentFactIds.push(parent);
  }
  return projected;
}

export function groupedSubmissionBlockers(detail:Awaited<ReturnType<typeof sourceDetail>>):string[] {
  if(detail.workflowBlockers.length)return detail.workflowBlockers;
  const facts=sourceFacts(detail);
  const saved=GroupInput.shape.groups.safeParse(detail.grouping?.groups);
  if(detail.grouping&&!saved.success)return ["Stored fact groups are invalid"];
  const groups=saved.success?saved.data:defaultSourceGroups(facts);
  return sourceGroupBlockers(facts,groups);
}

function sourceFacts(detail:Awaited<ReturnType<typeof sourceDetail>>):SourceFact[] {
  const facts=new Map<string,SourceFact>();
  for(const page of detail.pages)for(const fact of page.facts){
    const id=String(fact.id),prior=facts.get(id);
    if(prior){prior.sourcePageIds=[...new Set([...(prior.sourcePageIds??[]),page.id])];continue;}
    facts.set(id,{id,entityType:String(fact.entityType),payload:fact.payload,citations:fact.citations,
      requiredParentFactIds:fact.requiredParentFactIds as string[],sourcePageIds:[page.id]});
  }
  return [...facts.values()];
}
function currentGroupRevision(detail:Awaited<ReturnType<typeof sourceDetail>>):string {
  const facts=sourceFacts(detail),saved=GroupInput.shape.groups.safeParse(detail.grouping?.groups);
  return evidenceHash({cycleId:detail.cycle?.id,grouping:saved.success?saved.data:defaultSourceGroups(facts),
    workflowBlockers:detail.workflowBlockers,
    pages:detail.pages.map(page=>[page.id,page.evidenceSha256,page.proposedOutputSha256,page.decision])});
}

async function assertSealedGroupCurrent(client:EvidenceClient,sourceId:string,batch:SourceGroupBatch):Promise<void>{
  const latest=await sourceDetail(client,sourceId,String(batch.source_document_id),String(batch.cycle_id));
  if(!latest.copyReady||!latest.pages.length||latest.workflowBlockers.length||
    latest.pages.some(page=>page.decision!=="approved")||
    currentGroupRevision(latest)!==batch.evidence_revision)
    throw new EvidenceReviewError(409,"stale_group","The sealed group no longer matches approved source evidence");
}

export async function sourceDetail(client:EvidenceClient,id:string,requestedDocumentId?:string,requestedCycleId?:string,
  snapshotOffset=0,snapshotLimit=50) {
  const identity=await sourceIdentity(client,id);
  const {preparation,...publicIdentity}=identity;
  const documentId=requestedDocumentId??identity.documentId;
  if(requestedDocumentId&&identity.kind==="web"){
    const belongs=(await client.query(`SELECT 1 FROM web_snapshots WHERE web_source_id=$1 AND source_document_id=$2`,[id,requestedDocumentId])).rows.length;
    if(!belongs)throw new EvidenceReviewError(404,"snapshot_not_found","Snapshot does not belong to this source");
  } else if(requestedDocumentId&&requestedDocumentId!==identity.documentId)
    throw new EvidenceReviewError(404,"source_not_found","Document does not belong to this source");
  const selectedSnapshotStatus=identity.kind==="web"&&documentId?
    (await client.query(`SELECT status FROM web_snapshots WHERE web_source_id=$1 AND source_document_id=$2
      ORDER BY captured_at DESC,id DESC LIMIT 1`,[id,documentId])).rows[0]?.status??null:null;
  const snapshots=identity.kind==="web"?(await client.query(`SELECT sn.id,sn.source_document_id AS "documentId",
    sn.captured_at AS "capturedAt",sn.archive_sha256 AS "archiveSha256",sn.status,
    COALESCE((SELECT reason FROM source_purge_receipts p
      WHERE p.source_document_id=COALESCE(sn.source_document_id,discarded.source_document_id)),
      CASE WHEN discarded.id IS NOT NULL THEN 'maintenance_discard_pending' END) AS "purgeReason"
    FROM web_snapshots sn LEFT JOIN source_snapshot_maintenance_discards discarded ON discarded.snapshot_id=sn.id
    WHERE sn.web_source_id=$1 ORDER BY sn.captured_at DESC,sn.id DESC LIMIT $2 OFFSET $3`,
    [id,snapshotLimit,snapshotOffset])).rows:[];
  const snapshotTotal=identity.kind==="web"?Number((await client.query(`SELECT count(*)::int AS total FROM web_snapshots WHERE web_source_id=$1`,[id])).rows[0]?.total??0):0;
  const retired=(await client.query("SELECT id,created_at FROM source_retirements WHERE source_id=$1",[id])).rows[0]??null;
  const capturePurge=!documentId&&identity.kind==="file"?(await client.query(`SELECT r.id,r.deletion,r.created_at
    FROM source_capture_removal_receipts r WHERE r.capture_id=$1`,[id])).rows[0]??null:null;
  if(!documentId)return {source:{...publicIdentity,currentDocumentId:identity.documentId},cycle:null,
    revision:evidenceHash({sourceId:id,monitorState:identity.monitorState,snapshotTotal,retired:retired?.id??null,
      preparation:preparation?.state??null,purgeReceipt:capturePurge?.created_at??null}),
    pages:[],cycles:[],currentCycleId:null,topo:null,ingestion:null,
    workflowBlockers:identity.latestCheckStatus==="failed"?[`Web capture failed: ${identity.latestCheckError??"inspect the failed check"}`]:[],
    issues:[],coverageIssues:[],timeline:preparation?[{id,kind:"capture",at:preparation.createdAt,
      details:preparation},...(capturePurge?[{id:capturePurge.id,kind:"capture_purged",at:capturePurge.created_at,
        details:capturePurge.deletion}]:[])]:identity.kind==="web"?(await client.query(`SELECT id,event_kind AS kind,created_at AS at,
      jsonb_build_object('actorUserId',actor_user_id) AS details FROM source_monitor_events
      WHERE web_source_id=$1 ORDER BY created_at,id`,[id])).rows:[],snapshots,snapshotTotal,batches:[],copyReady:false,
    purgeReceipt:capturePurge?{reason:"admin_removed",deletion:capturePurge.deletion,created_at:capturePurge.created_at}:null,retired};
  const cycles=(await client.query(`SELECT c.id,c.state,r.status AS "runStatus",c.created_at AS "createdAt"
    FROM source_cycles c JOIN ingestion_runs r ON r.id=c.id WHERE c.source_document_id=$1
    ORDER BY c.created_at DESC,c.id DESC`,[documentId])).rows;
  const currentCycleId=cycles[0]?.id??null;
  const cycle=await currentCycle(client,documentId,requestedCycleId);
  if(requestedCycleId&&!cycle)throw new EvidenceReviewError(404,"cycle_not_found","Cycle does not belong to this source");
  const purgeReceipt=(await client.query("SELECT reason,deletion,created_at FROM source_purge_receipts WHERE source_document_id=$1",[documentId])).rows[0]??null;
  const copyReady=(await client.query(`SELECT 1 FROM source_copy_receipts r JOIN source_documents d
    ON d.id=r.source_document_id AND d.sha256=r.prepared_sha256 WHERE d.id=$1`,[documentId])).rows.length>0;
  const isCurrent=cycle?.id===currentCycleId;
  const view=isCurrent?await loadReviewWorkspace(client,documentId):null;
  const pages=!purgeReceipt&&isCurrent&&view&&view.run&&view.run.id===cycle?.id
    ?pageProjection(view):[];
  const topo=!purgeReceipt&&isCurrent&&cycle?await sourceTopoProjection(client,documentId,String(cycle.id)):null;
  const runtimeJobs=await sourceRuntimeJobs(client,pages.map(page=>page.id));
  const automaticReviewRetries=runtimeJobs.filter(job=>job.automaticRetryPending).length;
  const failedReviews=Number(view?.bound.pending.reviewFailed??0);
  const reviewFailure=reviewFailureMessage(failedReviews,automaticReviewRetries);
  const projectPages=()=>pages.map(page=>{
    const check=topo?.pageCheck(page.id);
    const localUnits=new Set(topo?.units.filter(unit=>unit.pageId===page.id).map(unit=>unit.key)??[]);
    const runtimeJob=runtimeJobs.find(job=>job.pageId===page.id);
    return {...page,runtimeReview:runtimeJob?{jobId:runtimeJob.jobId,state:runtimeJob.state,errorCode:runtimeJob.errorCode,
      automaticRetry:runtimeJob.automaticRetry,automaticRetryPending:runtimeJob.automaticRetryPending,
      retryable:!retired&&!purgeReceipt&&!batches.length&&cycle?.state==='active'&&
        runtimeJob.checkpointReady&&
        !runtimeJob.automaticRetryPending&&
        ['failed','cancelled'].includes(runtimeJob.state)}:null,
      topoFacts:(topo?.records??[]).filter(fact=>localUnits.has(fact.sourceUnitKey)),
      topoReview:topo?{visualStatus:check?.decision??'pending',reviewerUserId:check?.reviewer_user_id??null}:null};
  });
  const workflowBlockers=[
    ...(selectedSnapshotStatus&&selectedSnapshotStatus!=="completed"?[`Web capture is ${selectedSnapshotStatus}; finish the full site snapshot before review`]:[]),
    ...(identity.kind==="web"&&identity.latestCheckStatus==="failed"&&(!requestedDocumentId||requestedDocumentId===identity.documentId)
      ?[`Latest web capture failed: ${identity.latestCheckError??"inspect the failed check"}`]:[]),
    ...(reviewFailure?[reviewFailure]:[]),
    ...(view?.readiness.processing?["Processing and automated review are still running"]:[]),
    ...(view?.coverageIssues.length?[`${view.coverageIssues.length} source route table rows are missing, duplicated, or misnamed`]:[]),
    ...(view?[
    ...(view.issues.some(issue=>!issue.resolution)?["Resolve open interpretation issues with page feedback"]:[]),
    ...(view.subjects.some(subject=>subject.stale||subject.reviewIssues.length||
      (!['topo_asset','legend','candidate'].includes(subject.subjectKind)&&subject.publicationIssues.length))
      ?["Resolve changed or invalid fact dependencies"]:[])
    ]:[])];
  const issues=view?view.issues.filter(issue=>!issue.resolution).map(issue=>({id:String(issue.id),
    pageId:issue.pageId?String(issue.pageId):null,candidateId:issue.candidateId?String(issue.candidateId):null,
    kind:String(issue.kind),findingType:issue.findingType?String(issue.findingType):null,
    rationale:String(issue.rationale??"Review this source evidence"),citedText:issue.citedText??null,
    evidence:issue.evidence??null})):[];
  const decisions=pages.length?(await client.query(`SELECT d.source_page_id,p.page_number,d.evidence_sha256,
    d.proposed_output_sha256,d.decision,d.feedback_prompt,d.actor_user_id,d.created_at
    FROM source_page_decisions d JOIN source_cycles c ON c.id=d.cycle_id
    JOIN source_pages p ON p.id=d.source_page_id
    WHERE c.source_document_id=$1 OR c.source_document_id IN(
      SELECT source_document_id FROM web_snapshots WHERE web_source_id=$2)
      OR c.source_document_id IN(SELECT other.source_document_id FROM source_versions current
        JOIN source_versions other ON other.workspace_document_id=current.workspace_document_id
        WHERE current.source_document_id=$1)
    ORDER BY d.created_at DESC,d.id DESC LIMIT 2000`,[documentId,identity.kind==='web'?id:null])).rows:[];
  for(const page of pages){
    const decision=decisions.find((item:Row)=>Number(item.page_number)===page.pageNumber&&
      item.evidence_sha256===page.evidenceSha256&&
      item.proposed_output_sha256===page.proposedOutputSha256);
    Object.assign(page,{decision:decision?.decision??"pending",
      feedbackPrompt:decision?.feedback_prompt??null,decisionActorId:decision?.actor_user_id??null});
  }
  const timeline=cycle?(await client.query(`SELECT id,event_kind AS kind,created_at AS at,details FROM source_cycle_events WHERE cycle_id=$1
    UNION ALL SELECT d.id,'input_captured',d.created_at,
      jsonb_build_object('sha256',d.sha256,'mediaType',d.media_type,'sourceKind',d.source_kind)
      FROM source_documents d WHERE d.id=$2
    UNION ALL SELECT id,'parse',created_at,jsonb_build_object('status',status,'parser',parser_plan,'error',error_message)
      FROM ingestion_runs WHERE id=$1
    UNION ALL SELECT d.id,'page_'||d.decision,d.created_at,
      jsonb_build_object('pageId',d.source_page_id,'feedbackPrompt',d.feedback_prompt,'actorUserId',d.actor_user_id,
        'evidenceSha256',d.evidence_sha256,'proposedOutputSha256',d.proposed_output_sha256)
      FROM source_page_decisions d WHERE d.cycle_id=$1
    UNION ALL SELECT copy.id,'source_copied',copy.verified_at,copy.rockdb_receipt
      FROM source_copy_receipts copy WHERE copy.source_document_id=$2
    UNION ALL SELECT id,'codex_interpretation',created_at,jsonb_build_object('status',status,'summary',summary_json)
      FROM llm_runtime_reviews WHERE ingestion_run_id=$1
    UNION ALL SELECT a.id,'submission_'||a.state,a.created_at,COALESCE(a.receipt,jsonb_build_object('errorCode',a.error_code))
      FROM submission_batch_attempts a JOIN submission_batches b ON b.id=a.batch_id
      JOIN document_final_stamps s ON s.id=b.document_stamp_id WHERE s.ingestion_run_id=$1
    UNION ALL SELECT b.id,'group_sealed',b.created_at,jsonb_build_object('groupId',b.group_id,
      'envelopeSha256',b.envelope_sha256,'actorUserId',b.actor_user_id)
      FROM source_group_batches b WHERE b.cycle_id=$1
    UNION ALL SELECT a.id,'submission_'||a.state,a.created_at,COALESCE(a.receipt,jsonb_build_object('errorCode',a.error_code))
      FROM source_group_attempts a JOIN source_group_batches b ON b.id=a.batch_id WHERE b.cycle_id=$1
    UNION ALL SELECT a.id,'batch_abandoned',a.created_at,jsonb_build_object('batchId',a.batch_id,
      'actorUserId',a.actor_user_id,'reason','admin_removed')
      FROM source_group_abandonments a JOIN source_group_batches b ON b.id=a.batch_id WHERE b.cycle_id=$1
    UNION ALL SELECT abandoned.id,'batch_abandoned',abandoned.created_at,
      jsonb_build_object('batchId',abandoned.batch_id,'sourceId',abandoned.source_id,
        'actorUserId',abandoned.actor_user_id,'reason',abandoned.reason)
      FROM source_batch_abandonments abandoned JOIN submission_batches b ON b.id=abandoned.batch_id
      JOIN document_final_stamps s ON s.id=b.document_stamp_id WHERE s.ingestion_run_id=$1
    UNION ALL SELECT purge.id,'source_purged',purge.created_at,
      jsonb_build_object('reason',purge.reason,'deletion',purge.deletion)
      FROM source_purge_receipts purge WHERE purge.source_document_id=$2
    ORDER BY at,id`,[cycle.id,documentId])).rows:[];
  const batches=cycle?(await client.query(`SELECT b.id,1::int AS total,
    CASE WHEN EXISTS(SELECT 1 FROM source_group_attempts a WHERE a.batch_id=b.id AND a.state='succeeded')
      THEN 1 ELSE 0 END AS succeeded
    FROM source_group_batches b WHERE b.cycle_id=$1 ORDER BY b.created_at,b.id`,[cycle.id])).rows:[];
  const grouping=cycle?(await client.query(`SELECT revision,groups FROM source_batch_grouping_revisions WHERE cycle_id=$1
    ORDER BY revision DESC LIMIT 1`,[cycle.id])).rows[0]??null:null;
  const revision=cycle?evidenceHash({cycleId:cycle.id,cycleState:cycle.state,retired:retired?.id??null,
    monitorState:identity.monitorState,copyReady,purgeReceipt:purgeReceipt?.created_at??null,
    groupingRevision:grouping?.revision??0,batches,runtimeJobs,
    reviewSetSha256:view?.reviewSetSha256??null,pages:pages.map(page=>[page.id,page.evidenceSha256,
      page.proposedOutputSha256,page.decision,page.decisionActorId])}):
    evidenceHash({sourceId:id,documentId,monitorState:identity.monitorState,retired:retired?.id??null});
  return {source:{...publicIdentity,documentId,snapshotStatus:selectedSnapshotStatus,currentDocumentId:identity.documentId},cycle:cycle?{id:cycle.id,state:cycle.state,runStatus:cycle.run_status,
    createdAt:cycle.created_at}:null,cycles,currentCycleId,revision,pages:projectPages(),topo:topo?.summary??null,
    ingestion:cycle?{completedPages:Math.max(0,Number(cycle.next_page_number??1)-1),
      totalPages:cycle.page_count==null?null:Number(cycle.page_count),checkpointAt:cycle.checkpoint_at??null}:null,
    workflowBlockers,timeline,snapshots,snapshotTotal,batches,grouping,copyReady,
    issues,coverageIssues:view?.coverageIssues??[],reviewSetSha256:view?.reviewSetSha256??null,readiness:view?.readiness??null,
    purgeReceipt,retired};
}

async function publishReadyGroups(sourceId:string,actor:WorkspaceActor,context:TopomareBrowserRequestContext,
  catalog:SubjectCatalogClient){
  const detail=await sourceDetail(pool,sourceId);
  if(!detail.cycle||detail.cycle.state!=="active"||!detail.copyReady||detail.retired||
    !detail.pages.length||detail.pages.some(page=>page.decision!=="approved")||
    !(await pool.query("SELECT rockingest_automation_allowed() AS allowed")).rows[0]?.allowed)
    return {state:"waiting",blockers:["Review, source copy or automation is incomplete"]};
  const facts=sourceFacts(detail),saved=GroupInput.shape.groups.safeParse(detail.grouping?.groups);
  const groups=saved.success?saved.data:defaultSourceGroups(facts);
  const blockers=groupedSubmissionBlockers(detail);
  if(blockers.length)return {state:"waiting",blockers};
  const revision=currentGroupRevision(detail);
  const sealInput={requestId:randomUUID(),evidenceRevision:revision};
  const sealed=await evidenceOperation<Row[]>(pool,actor,`source.groups.seal:${detail.cycle.id}`,
    sealInput,async client=>{
      await lockDocument(client,String(detail.source.documentId));
      const current=await sourceDetail(client,sourceId);
      const currentRevision=currentGroupRevision(current);
      if(currentRevision!==revision||current.cycle?.state!=="active"||!current.copyReady||current.retired||
        current.workflowBlockers.length||current.pages.some(page=>page.decision!=="approved"))
        throw new EvidenceReviewError(409,"stale_source","The review changed before its groups could be sealed");
      const source=(await client.query(`SELECT d.sha256,r.id AS copy_id FROM source_documents d JOIN source_copy_receipts r
        ON r.source_document_id=d.id AND r.prepared_sha256=d.sha256 WHERE d.id=$1`,[detail.source.documentId])).rows[0] as Row|undefined;
      if(!source)throw new EvidenceReviewError(409,"source_copy_required","RockDB has not verified the prepared source");
      const batches:Row[]=[];
      for(const group of groups){
        let batch=(await client.query("SELECT * FROM source_group_batches WHERE cycle_id=$1 AND group_id=$2",
          [detail.cycle!.id,group.id])).rows[0] as Row|undefined;
        if(!batch){
          const members=facts.filter(fact=>group.memberIds.includes(fact.id));
          const envelope=sealSourceGroup({cycleId:detail.cycle!.id,group,sourceDocumentId:String(detail.source.documentId),
            sourceSha256:String(source.sha256),evidenceRevision:revision,actorUserId:actor.topomareUserId,facts:members});
          const digest=createHash("sha256").update(canonicalJson(envelope)).digest("hex");
          batch=(await client.query(`INSERT INTO source_group_batches(cycle_id,source_document_id,group_id,evidence_revision,
            envelope,envelope_sha256,actor_user_id,request_id) VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8) RETURNING *`,
            [detail.cycle!.id,detail.source.documentId,group.id,revision,JSON.stringify(envelope),digest,
              actor.topomareUserId,randomUUID()])).rows[0] as Row;
        }
        if(batch.evidence_revision!==revision)throw new EvidenceReviewError(409,"sealed_group_changed","A sealed group belongs to different review evidence");
        batches.push(batch);
      }
      return batches;
    });
  const attempts=[];
  for(const batch of sealed){
    if(String(batch.actor_user_id)!==actor.topomareUserId){
      attempts.push({id:batch.id,state:"waiting",reason:"approving_user_required"});continue;
    }
    const latest=await sourceDetail(pool,sourceId,String(batch.source_document_id),String(batch.cycle_id));
    if(!latest.copyReady||!latest.pages.length||latest.workflowBlockers.length||
      latest.pages.some(page=>page.decision!=="approved")||
      currentGroupRevision(latest)!==batch.evidence_revision){
      attempts.push({id:batch.id,state:"waiting",reason:"stale_group"});continue;
    }
    attempts.push(await submitSealedGroup(batch as SourceGroupBatch,actor,context,catalog,pool,
      (client,sealed)=>assertSealedGroupCurrent(client,sourceId,sealed)));
  }
  return {state:attempts.every(item=>item.state==="succeeded")?"succeeded":"failed",batches:attempts};
}

export async function registerSourceQueueRoutes(app:FastifyInstance,platform:TopomareBrowserUpstream,
  catalog:SubjectCatalogClient){
  const automaticSubmissionEnabled=["1","true","yes","on"].includes(
    String(process.env.SOURCE_AUTOMATIC_SUBMISSION_ENABLED??"").toLowerCase());
  const authorized=(permission:WorkspacePermission,mutation:boolean,
    handler:(request:FastifyRequest,reply:FastifyReply)=>Promise<unknown>)=>evidenceHandler(async (request,reply)=>{
      await authorizeWorkspaceRequest(platform,request.headers,{permission,mutation});
      return handler(request,reply);
    });
  const sourceQueuePage=async(request:FastifyRequest,includeActivity:boolean)=>{
    evidenceActor(request);const query=ListQuery.parse(request.query);
    const result=await pool.query(`WITH sources AS(
      SELECT d.id,'file'::text AS kind,d.original_filename AS name,NULL::text AS url,
        d.id AS document_id,NULL::text AS monitor_state,NULL::text AS snapshot_status,
        NULL::text AS latest_check_status,d.created_at
      FROM source_documents d WHERE d.source_kind='file_upload'
      UNION ALL
      SELECT w.id,'web',w.display_name,w.start_url,
        (SELECT sn.source_document_id FROM web_snapshots sn WHERE sn.web_source_id=w.id
          AND sn.source_document_id IS NOT NULL AND ${availableWebSnapshotSql("sn")}
          ORDER BY sn.captured_at DESC,sn.id DESC LIMIT 1),
        w.monitoring_status,
        (SELECT sn.status FROM web_snapshots sn WHERE sn.web_source_id=w.id
          AND sn.source_document_id IS NOT NULL AND ${availableWebSnapshotSql("sn")}
          ORDER BY sn.captured_at DESC,sn.id DESC LIMIT 1),
        (SELECT check_row.status FROM web_source_checks check_row WHERE check_row.web_source_id=w.id
          ORDER BY check_row.created_at DESC,check_row.id DESC LIMIT 1),
        w.created_at FROM web_sources w
      UNION ALL
      SELECT c.id,'file',c.filename,NULL::text,NULL::uuid,c.state,NULL::text,NULL::text,c.created_at
        FROM source_captures c WHERE c.source_document_id IS NULL
          AND (c.state IN ('queued','preparing','failed') OR EXISTS(
            SELECT 1 FROM source_retirements ret WHERE ret.source_id=c.id))
    ), projected AS(
      SELECT s.*,c.id AS cycle_id,c.state AS cycle_state,r.status AS run_status,
        r.next_page_number,r.page_count,
        topo_summary.value AS topo,
        p.reason AS purge_reason,t.id AS retirement_id,
        CASE WHEN t.id IS NOT NULL OR p.reason='admin_removed' OR s.monitor_state='archived' THEN 'removed'
          WHEN s.kind='file' AND s.document_id IS NULL AND s.monitor_state='failed' THEN 'failed'
          WHEN s.kind='web' AND s.latest_check_status='failed' AND s.document_id IS NULL THEN 'failed'
          WHEN s.kind='web' AND s.latest_check_status='failed' THEN 'needs_attention'
          WHEN c.state='suspended' OR s.monitor_state='paused' THEN 'suspended'
          WHEN c.state='ended' AND p.reason IS NULL THEN 'ended'
          WHEN r.status='failed' THEN 'failed'
          WHEN p.reason='completed' THEN 'completed'
          WHEN r.status IN ('queued','processing') THEN 'processing'
          WHEN s.snapshot_status IS NOT NULL AND s.snapshot_status<>'completed' THEN 'needs_attention'
          WHEN NOT COALESCE((prerequisites.value->'completion'->>'complete')::boolean,false)
            THEN CASE WHEN COALESCE((prerequisites.value->>'reviewFailed')::int,0)>0 THEN 'needs_attention' ELSE 'processing' END
          WHEN topo_summary.value IS NOT NULL THEN topo_summary.value->>'state'
          WHEN COALESCE((prerequisites.value->>'reviewFailed')::int,0)>0
            OR COALESCE(quality.open_findings,false)
            OR COALESCE(quality.unresolved_candidates,false)
            OR COALESCE(quality.incomplete_route_rows,false) THEN 'needs_attention'
          WHEN r.status='completed' AND copy.id IS NOT NULL
            AND (prerequisites.value->>'adjudicated')::boolean
            AND COALESCE((prerequisites.value->>'ocr')::int,0)=0
            AND COALESCE((prerequisites.value->>'review')::int,0)=0 THEN 'review'
          ELSE 'processing' END AS queue_status,
        (SELECT count(*)::int FROM web_snapshots sn WHERE sn.web_source_id=s.id
          AND ${availableWebSnapshotSql("sn")}) AS snapshot_count
      FROM sources s LEFT JOIN LATERAL(SELECT * FROM source_cycles
        WHERE source_document_id=s.document_id ORDER BY created_at DESC,id DESC LIMIT 1)c ON true
      LEFT JOIN ingestion_runs r ON r.id=c.id
      LEFT JOIN LATERAL(SELECT j.* FROM topo_record_jobs j WHERE j.source_document_id=s.document_id
        ORDER BY j.created_at DESC,j.id DESC LIMIT 1) topo_job ON true
      LEFT JOIN LATERAL(SELECT rev.*,approval.id AS approval_id FROM topo_record_revisions rev
        LEFT JOIN topo_export_approvals approval ON approval.revision_id=rev.id
        WHERE rev.source_document_id=s.document_id ORDER BY rev.created_at DESC,rev.id DESC LIMIT 1) topo_revision ON true
      LEFT JOIN LATERAL(SELECT topo_revision.ingestion_run_id=r.id
        AND topo_revision.source_sha256=(SELECT sha256 FROM source_documents WHERE id=s.document_id)
        AND (topo_job.id IS NULL OR topo_job.id=topo_revision.topo_job_id) AS current) topo_binding ON true
      LEFT JOIN LATERAL(SELECT CASE
        WHEN topo_job.state IN ('queued','running','passes_complete','finalizing') THEN 'processing'
        WHEN topo_job.state='failed' THEN 'failed'
        WHEN NOT COALESCE(topo_binding.current,false) THEN 'needs_attention'
        WHEN EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(topo_revision.verification_receipt->'issues','[]'::jsonb)) issue
          WHERE issue->>'code' NOT IN ('visual_verification_required','image_unresolved','image_assessment_contradiction',
            'uncited_image_label','image_region_unassessed','image_pass_disagreement','model_image_region_mismatch')) THEN 'needs_attention'
        WHEN topo_revision.approval_id IS NOT NULL AND (topo_revision.verification_receipt->>'ready')::boolean THEN 'completed'
        ELSE 'review' END AS state) topo_state ON true
      LEFT JOIN LATERAL(SELECT CASE WHEN topo_job.id IS NULL AND topo_revision.id IS NULL THEN NULL ELSE
        jsonb_build_object('state',topo_state.state,'revisionId',topo_revision.id,
          'revisionCurrent',COALESCE(topo_binding.current,false),
          'reviewStatus',CASE WHEN topo_binding.current AND topo_revision.approval_id IS NOT NULL THEN 'approved' ELSE 'pending' END,
          'recordCount',jsonb_array_length(COALESCE(topo_revision.records,'[]'::jsonb)),
          'routeRows',COALESCE((topo_revision.verification_receipt->'counts'->>'routeRows')::int,0),
          'issueCount',jsonb_array_length(COALESCE(topo_revision.verification_receipt->'issues','[]'::jsonb)),
          'job',CASE WHEN topo_job.id IS NULL THEN NULL ELSE jsonb_build_object('id',topo_job.id,'state',topo_job.state,
            'completedPages',topo_job.completed_pages,'totalPages',topo_job.total_pages,'errorCode',topo_job.error_code) END) END AS value
        ) topo_summary ON true
      LEFT JOIN LATERAL(SELECT rockingest_document_prerequisites(r.id) AS value) prerequisites ON r.id IS NOT NULL
      LEFT JOIN LATERAL(SELECT
        EXISTS(SELECT 1 FROM llm_runtime_reviews review
          JOIN llm_runtime_review_findings finding ON finding.review_id=review.id
          WHERE review.ingestion_run_id=r.id AND finding.status='pending'
            AND review.id=(SELECT latest.id FROM llm_runtime_reviews latest
              WHERE latest.ingestion_run_id=review.ingestion_run_id AND latest.source_page_id=review.source_page_id
              ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)) AS open_findings,
        EXISTS(SELECT 1 FROM candidate_entities candidate
          LEFT JOIN LATERAL(SELECT proposal.status,proposal.proposed_decision_json
            FROM codex_candidate_decision_proposals proposal WHERE proposal.candidate_entity_id=candidate.id
            ORDER BY proposal.created_at DESC,proposal.id DESC LIMIT 1) proposal ON true
          WHERE candidate.ingestion_run_id=r.id AND (proposal.status IS NULL
            OR proposal.status IN ('blocked','refused')
            OR proposal.proposed_decision_json->>'decision'='needs_more_context')) AS unresolved_candidates,
        EXISTS(SELECT 1 FROM source_pages page
          CROSS JOIN LATERAL jsonb_array_elements(COALESCE(page.artifact->'tables','[]'::jsonb)) table_row
          CROSS JOIN LATERAL jsonb_array_elements(COALESCE(table_row.value->'rows','[]'::jsonb)) source_row
          WHERE page.ingestion_run_id=r.id AND page.artifact->'source'->>'kind'='web_snapshot'
            AND table_row.value->'headers' ?| ARRAY['Name','Route Name','Nome','Nome da Via']
            AND table_row.value->'headers' ?| ARRAY['Grade','Grau','Difficulty','Dificuldade']
            AND COALESCE((source_row.value->>'rowIndex')::int,0)>=0
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(source_row.value->'cells','[]'::jsonb)) cell
              WHERE cell.value->>'header'='true' OR cell.value->>'columnHeader'='true')
            AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(table_row.value->'headers') WITH ORDINALITY AS heading(value,position)
              JOIN LATERAL jsonb_array_elements(COALESCE(source_row.value->'cells','[]'::jsonb)) AS route_cell(value)
                ON (route_cell.value->>'columnIndex')::int=heading.position-1
              WHERE lower(heading.value) IN ('name','route name','nome','nome da via')
                AND btrim(route_cell.value->>'text')<>'')
            AND ((SELECT count(*) FROM candidate_entities candidate
              WHERE candidate.ingestion_run_id=r.id AND candidate.source_page_id=page.id
                AND candidate.entity_type IN ('sport_route','boulder_problem','multipitch_route')
                AND candidate.normalized_payload->>'tableKey'=table_row.value->>'tableKey'
                AND candidate.normalized_payload->>'renderedTableRowIndex'=source_row.value->>'rowIndex')<>1
              OR EXISTS(SELECT 1 FROM candidate_entities candidate
                WHERE candidate.ingestion_run_id=r.id AND candidate.source_page_id=page.id
                  AND candidate.entity_type IN ('sport_route','boulder_problem','multipitch_route')
                  AND candidate.normalized_payload->>'tableKey'=table_row.value->>'tableKey'
                  AND candidate.normalized_payload->>'renderedTableRowIndex'=source_row.value->>'rowIndex'
                  AND jsonb_array_length(COALESCE(candidate.raw_payload->'tableContext'->'sourceColumns','[]'::jsonb))
                    <jsonb_array_length(table_row.value->'headers'))
              OR EXISTS(SELECT 1 FROM candidate_entities candidate
                WHERE candidate.ingestion_run_id=r.id AND candidate.source_page_id=page.id
                  AND candidate.entity_type IN ('sport_route','boulder_problem','multipitch_route')
                  AND candidate.normalized_payload->>'tableKey'=table_row.value->>'tableKey'
                  AND candidate.normalized_payload->>'renderedTableRowIndex'=source_row.value->>'rowIndex'
                  AND candidate.entity_type::text<>(SELECT CASE
                    WHEN taxonomy.kind ~ '(boulder|bloco)' THEN 'boulder_problem'
                    WHEN taxonomy.kind ~ 'multipitch' THEN 'multipitch_route'
                    WHEN taxonomy.kind ~ '(single|sport|traditional|trad|adventure)' THEN 'sport_route'
                    ELSE NULL END FROM (SELECT COALESCE(string_agg(lower(route_cell.value->>'text'),' '),'') AS kind
                      FROM jsonb_array_elements_text(table_row.value->'headers') WITH ORDINALITY AS heading(value,position)
                      JOIN LATERAL jsonb_array_elements(COALESCE(source_row.value->'cells','[]'::jsonb)) route_cell(value)
                        ON (route_cell.value->>'columnIndex')::int=heading.position-1
                      WHERE lower(heading.value) IN ('style','estilo','climbing style','type','tipo','route type',
                        'single/multipitch','single/multipitch/boulder')) taxonomy))
        )) AS incomplete_route_rows
      ) quality ON r.id IS NOT NULL
      LEFT JOIN source_purge_receipts p ON p.source_document_id=s.document_id
      LEFT JOIN source_retirements t ON t.source_id=s.id
      LEFT JOIN source_documents prepared ON prepared.id=s.document_id
      LEFT JOIN source_copy_receipts copy ON copy.source_document_id=prepared.id AND copy.prepared_sha256=prepared.sha256
    ), filtered AS(SELECT * FROM projected WHERE (name ILIKE $1 OR id::text ILIKE $1 OR url ILIKE $1)
      AND ($2='all' OR queue_status=$2)),
    paged AS(SELECT * FROM filtered ORDER BY created_at DESC,id LIMIT $3 OFFSET $4)
    SELECT COALESCE((SELECT jsonb_agg(row_to_json(x)) FROM (
      SELECT id AS "sourceId",kind AS "sourceKind",name AS "displayName",url AS "sourceUrl",
        document_id AS "documentId",cycle_id AS "cycleId",cycle_state AS "cycleState",
        monitor_state AS "monitorState",queue_status AS status,snapshot_count AS "snapshotCount",
        topo,activity.value AS activity,created_at AS "createdAt" FROM paged f
        LEFT JOIN LATERAL(SELECT jsonb_build_object('preparedPages',GREATEST(0,COALESCE(f.next_page_number,1)-1),
          'totalPages',f.page_count,'runStatus',f.run_status,
          'aiReviewed',count(*) FILTER(WHERE latest.state='succeeded' AND rockingest_page_review_complete(latest.resource_id)),
          'aiRunning',count(*) FILTER(WHERE latest.state='running'),
          'aiQueued',count(*) FILTER(WHERE latest.state='queued'),
          'aiRateLimited',count(*) FILTER(WHERE latest.state='rate_limited'),
          'aiFailed',count(*) FILTER(WHERE latest.state IN('failed','cancelled'))) AS value
          FROM (SELECT DISTINCT ON(j.resource_id) j.state,j.resource_id FROM codex_jobs j
            JOIN source_pages p ON p.id=j.resource_id
            WHERE p.ingestion_run_id=f.cycle_id AND j.workload='runtime_review'
              AND j.resource_type='source_page'
            ORDER BY j.resource_id,j.created_at DESC,j.id DESC) latest
          WHERE $5::boolean) activity ON true
        ORDER BY created_at DESC,id)x),'[]'::jsonb) AS items,
      (SELECT count(*)::int FROM filtered) AS total`,[`%${query.q}%`,query.status,query.limit,query.offset,includeActivity]);
    return {...result.rows[0],pollAfterMs:5000} as {items:Row[];total:number;pollAfterMs:number};
  };
  // The existing queue response is strict in already-open web clients. Keep
  // its shape stable while the activity projection is introduced on v2.
  app.get("/api/internal/source-queue",authorized("read",false,async request=>{
    const {items,...page}=await sourceQueuePage(request,false);
    return {...page,items:items.map(({activity:_activity,...item})=>item)};
  }));
  app.get("/api/internal/source-queue/v2",authorized("read",false,request=>sourceQueuePage(request,true)));
  const sourceDetailReads = new CoalescedJsonReader();
  app.get("/api/internal/sources/:id/detail",authorized("read",false,async (request,reply)=>{
    evidenceActor(request);const {id}=Params.parse(request.params);
    const query=DetailQuery.parse(request.query);
    const key=JSON.stringify([id,query.documentId??null,query.cycleId??null,query.snapshotOffset,query.snapshotLimit]);
    const response=await sourceDetailReads.read(key,()=>
      sourceDetail(pool,id,query.documentId,query.cycleId,query.snapshotOffset,query.snapshotLimit));
    return reply.type('application/json; charset=utf-8').send(response);
  }));
  app.post("/api/internal/sources/:id/control",authorized("operate",true,async request=>{
    const {id}=Params.parse(request.params),actor=evidenceActor(request),input=ControlInput.parse(request.body);
    return evidenceOperation(pool,actor,`source.control:${id}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      if(identity.documentId)await lockDocument(client,identity.documentId);
      const before=await sourceDetail(client,id);
      if(before.retired)throw new EvidenceReviewError(409,"source_retired","This source has been removed");
      if(before.revision!==input.expectedRevision)throw new EvidenceReviewError(409,"stale_source","Source evidence changed; reload it");
      if(!before.cycle){
        if(identity.kind!=="web"||input.action==="end")
          throw new EvidenceReviewError(409,"cycle_not_started","This source has no active cycle");
        const monitorState=input.action==="suspend"?"paused":"active";
        await client.query("UPDATE web_sources SET monitoring_status=$2,updated_at=now() WHERE id=$1",[id,monitorState]);
        await client.query(`INSERT INTO source_monitor_events(web_source_id,event_kind,evidence_revision,actor_user_id)
          VALUES($1,$2,$3,$4)`,[id,input.action==="suspend"?"suspended":"continued",
            input.expectedRevision,actor.topomareUserId]);
        return {state:monitorState};
      }
      if(before.cycle.state==="ended"&&identity.kind==="web"&&input.action!=="end"){
        const monitorState=input.action==="suspend"?"paused":"active";
        await client.query("UPDATE web_sources SET monitoring_status=$2,updated_at=now() WHERE id=$1",[id,monitorState]);
        await client.query(`INSERT INTO source_monitor_events(web_source_id,event_kind,evidence_revision,actor_user_id)
          VALUES($1,$2,$3,$4)`,[id,input.action==="suspend"?"suspended":"continued",
            input.expectedRevision,actor.topomareUserId]);
        return {state:monitorState};
      }
      const target=input.action==="suspend"?"suspended":input.action==="continue"?"active":"ended";
      if(before.cycle.state===target)return {state:target,revision:before.revision};
      if(before.cycle.state==="ended")throw new EvidenceReviewError(409,"cycle_ended","An ended cycle cannot continue");
      await client.query(`UPDATE source_cycles SET state=$2,ended_at=CASE WHEN $2='ended' THEN now() ELSE NULL END WHERE id=$1`,
        [before.cycle.id,target]);
      if(target==="ended")await client.query(`UPDATE ingestion_runs SET status='failed',error_message='cycle_ended',
        completed_at=now() WHERE id=$1 AND status IN ('queued','processing')`,[before.cycle.id]);
      if(before.source.kind==="web"&&input.action!=="end")
        await client.query("UPDATE web_sources SET monitoring_status=$2,updated_at=now() WHERE id=$1",
          [id,input.action==="suspend"?"paused":"active"]);
      await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,evidence_revision,actor_user_id)
        VALUES($1,$2,$3,$4)`,[before.cycle.id,input.action==="end"&&before.source.kind==="web"?"snapshot_discarded":
        input.action==="end"?"ended":input.action==="suspend"?"suspended":"continued",input.expectedRevision,actor.topomareUserId]);
      if(identity.kind==="web"&&input.action==="end"){
        await client.query(`INSERT INTO source_purge_intents(source_document_id,source_copy_receipt_id,reason,actor_user_id)
          VALUES($1,(SELECT id FROM source_copy_receipts WHERE source_document_id=$1 ORDER BY verified_at DESC LIMIT 1),
            'snapshot_discarded',$2) ON CONFLICT(source_document_id) DO NOTHING`,
          [identity.documentId,actor.topomareUserId]);
      }
      return {state:target};
    });
  }));
  app.post("/api/internal/sources/:id/remove",authorized("configure",true,async request=>{
    const {id}=Params.parse(request.params),actor=evidenceActor(request),input=RemoveInput.parse(request.body);
    if(input.confirmSourceId!==id)throw new EvidenceReviewError(400,"confirmation_required","Confirm the exact source ID");
    return evidenceOperation(pool,actor,`source.remove:${id}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      if(identity.preparation){
        await client.query("SELECT id FROM capture_preparation_jobs WHERE capture_id=$1 AND state IN('queued','running') FOR UPDATE",[id]);
        const capture=(await client.query("SELECT source_document_id,state FROM source_captures WHERE id=$1 FOR UPDATE",[id])).rows[0];
        if(!capture||capture.source_document_id||['promoted','expanded'].includes(String(capture.state)))
          throw new EvidenceReviewError(409,"stale_capture","Capture preparation changed; reload it");
      }
      if(identity.documentId)await lockDocument(client,identity.documentId);
      const before=await sourceDetail(client,id);
      if(before.revision!==input.expectedRevision)throw new EvidenceReviewError(409,"stale_source","Source evidence changed; reload it");
      if(before.retired)return {id:before.retired.id,sourceId:id};
      const name=(await client.query(identity.kind==="web"?
        "SELECT display_name AS name FROM web_sources WHERE id=$1":
        identity.preparation?"SELECT filename AS name FROM source_captures WHERE id=$1":
        "SELECT original_filename AS name FROM source_documents WHERE id=$1",[id])).rows[0]?.name;
      const retirement=(await client.query(`INSERT INTO source_retirements(source_id,source_kind,source_name,
        evidence_revision,actor_user_id,request_id) VALUES($1,$2,$3,$4,$5,$6) RETURNING id`,
        [id,identity.kind,name,input.expectedRevision,actor.topomareUserId,input.requestId])).rows[0];
      if(identity.kind==="web")await client.query("UPDATE web_sources SET monitoring_status='archived',next_check_at=NULL,updated_at=now() WHERE id=$1",[id]);
      if(identity.preparation){
        await client.query(`UPDATE capture_preparation_jobs SET state='cancelled',phase='cancelled',completed_at=now(),
          lease_token=NULL,lease_expires_at=NULL WHERE capture_id=$1 AND state IN('queued','running')`,[id]);
        await client.query("UPDATE source_captures SET state='cancelled',updated_at=now() WHERE id=$1",[id]);
        await client.query(`UPDATE processing_generations SET state='superseded',
          blockers='["source_removed"]'::jsonb WHERE id=(SELECT processing_generation_id FROM source_captures WHERE id=$1)
            AND state='provisional'`,[id]);
        await client.query(`INSERT INTO source_capture_removal_intents(capture_id,retirement_id,actor_user_id)
          VALUES($1,$2,$3)`,[id,retirement!.id,actor.topomareUserId]);
      }
      const cycles=(await client.query(`UPDATE source_cycles SET state='ended',ended_at=now()
        WHERE state<>'ended' AND source_document_id IN(
          SELECT $1::uuid WHERE $2='file'
          UNION SELECT source_document_id FROM web_snapshots WHERE web_source_id=$1 AND source_document_id IS NOT NULL)
        RETURNING id`,[id,identity.kind])).rows;
      if(cycles.length)await client.query(`UPDATE ingestion_runs SET status='failed',error_message='source_removed',
        completed_at=now() WHERE id=ANY($1::uuid[]) AND status IN ('queued','processing')`,
        [cycles.map(cycle=>cycle.id)]);
      for(const cycle of cycles)await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,actor_user_id,details)
        VALUES($1,'ended',$2,jsonb_build_object('reason','admin_removed'))`,[cycle.id,actor.topomareUserId]);
      await client.query(`INSERT INTO source_batch_abandonments(batch_id,source_id,evidence_revision,actor_user_id)
        SELECT b.id,$1,$2,$3 FROM submission_batches b JOIN document_final_stamps stamp
          ON stamp.id=b.document_stamp_id
        WHERE stamp.source_document_id IN (
          SELECT $1::uuid WHERE $4='file'
          UNION SELECT source_document_id FROM web_snapshots WHERE web_source_id=$1 AND source_document_id IS NOT NULL)
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(b.sealed_members) member
            WHERE NOT EXISTS (SELECT 1 FROM submission_batch_attempts attempt
              WHERE attempt.batch_id=b.id AND attempt.member_kind=member->>'kind'
                AND attempt.member_id=(member->>'id')::uuid AND attempt.state='succeeded'))
        ON CONFLICT(batch_id) DO NOTHING`,
        [id,input.expectedRevision,actor.topomareUserId,identity.kind]);
      await client.query(`INSERT INTO source_group_abandonments(batch_id,source_id,evidence_revision,actor_user_id)
        SELECT b.id,$1,$2,$3 FROM source_group_batches b
        WHERE b.source_document_id IN (
          SELECT $1::uuid WHERE $4='file'
          UNION SELECT source_document_id FROM web_snapshots WHERE web_source_id=$1 AND source_document_id IS NOT NULL)
          AND NOT EXISTS(SELECT 1 FROM source_group_attempts a WHERE a.batch_id=b.id AND a.state='succeeded')
        ON CONFLICT(batch_id) DO NOTHING`,
        [id,input.expectedRevision,actor.topomareUserId,identity.kind]);
      return {id:retirement!.id,sourceId:id};
    });
  }));
  app.post('/api/internal/sources/:id/pages/:pageId/runtime-review-retry',authorized('operate',true,async request=>{
    const {id,pageId}=PageParams.parse(request.params),actor=evidenceActor(request),input=RuntimeRetryInput.parse(request.body);
    return evidenceOperation(pool,actor,`source.runtime.retry:${pageId}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      if(identity.documentId)await lockDocument(client,identity.documentId);
      const detail=await sourceDetail(client,id);
      if(!identity.documentId||detail.revision!==input.expectedRevision||!detail.cycle||
        detail.cycle.state!=='active'||detail.cycle.id!==detail.currentCycleId||detail.retired||detail.purgeReceipt||detail.batches.length)
        throw new EvidenceReviewError(409,'stale_source','Refresh the active source before retrying an automated review');
      const page=detail.pages.find(page=>page.id===pageId);
      if(!page?.runtimeReview?.retryable||page.runtimeReview.jobId!==input.jobId)
        throw new EvidenceReviewError(409,'stale_runtime_review','Refresh this page before retrying its current failed review');
      return enqueueSourceRuntimeRetry(client,{documentId:identity.documentId,cycleId:String(detail.cycle.id),pageId,jobId:input.jobId});
    });
  }));
  app.post("/api/internal/sources/:id/pages/:pageId/decision",authorized("review",true,async request=>{
    const {id,pageId}=PageParams.parse(request.params),actor=evidenceActor(request),input=PageDecisionInput.parse(request.body);
    const result=await evidenceOperation(pool,actor,`source.page:${pageId}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      if(identity.documentId)await lockDocument(client,identity.documentId);
      const before=await sourceDetail(client,id);
      if(before.revision!==input.expectedRevision||!before.cycle||before.cycle.state!=="active")
        throw new EvidenceReviewError(409,"stale_source","Source evidence changed or processing is inactive");
      if(!before.copyReady)throw new EvidenceReviewError(409,"source_copy_required","RockDB has not verified the prepared source copy");
      if(before.batches.length)throw new EvidenceReviewError(409,"batch_already_sealed","Start a new cycle to review changed evidence");
      if(input.decision==="approved"&&before.workflowBlockers.length)
        throw new EvidenceReviewError(409,"review_unresolved",before.workflowBlockers.join("; "));
      const page=before.pages.find(item=>item.id===pageId);
      if(!page||page.evidenceSha256!==input.evidenceSha256||page.proposedOutputSha256!==input.proposedOutputSha256)
        throw new EvidenceReviewError(409,"stale_page","Page evidence or proposed facts changed");
      const inserted=(await client.query(`INSERT INTO source_page_decisions(cycle_id,source_page_id,evidence_sha256,
        proposed_output_sha256,decision,feedback_prompt,actor_user_id,request_id)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING id,decision`,[before.cycle.id,pageId,
          page.evidenceSha256,page.proposedOutputSha256,input.decision,input.feedbackPrompt??null,actor.topomareUserId,input.requestId])).rows[0];
      if(input.decision==="sent_back"){
        await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,evidence_revision,actor_user_id,details)
          VALUES($1,'diagnosis',$2,$3,$4::jsonb)`,[before.cycle.id,input.expectedRevision,actor.topomareUserId,
            JSON.stringify({state:"pending",pageId,decisionId:inserted!.id,feedbackPrompt:input.feedbackPrompt})]);
        await client.query(`INSERT INTO codex_jobs(workload,resource_type,resource_id,input_json)
          VALUES('targeted_repair','source_page_decision',$1,$2::jsonb)`,
          [inserted!.id,JSON.stringify({task:"diagnose_refusal",cycleId:before.cycle.id})]);
      }
      return inserted;
    });
    if(input.decision!=="approved"||!automaticSubmissionEnabled||
      !(await pool.query("SELECT rockingest_automation_allowed() AS allowed")).rows[0]?.allowed)return result;
    const after=await sourceDetail(pool,id);
    if(!after.source.documentId||!after.pages.length||!after.pages.every(page=>
      page.decision==="approved"))return result;
    try{return {...result,publication:await publishReadyGroups(id,actor,platform.context(request.headers),catalog)};}
    catch(error){return {...result,publication:{state:"failed",code:error instanceof Error&&"code" in error?
      String(error.code):"submission_failed"}};}
  }));
  app.post("/api/internal/sources/:id/groups",authorized("operate",true,async request=>{
    await authorizeWorkspaceRequest(platform,request.headers,{permission:"review",mutation:true});
    const {id}=Params.parse(request.params),actor=evidenceActor(request),input=GroupInput.parse(request.body);
    const result=await evidenceOperation(pool,actor,`source.groups:${id}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      if(identity.documentId)await lockDocument(client,identity.documentId);
      const before=await sourceDetail(client,id);
      if(before.revision!==input.expectedRevision||!before.cycle||before.cycle.state!=="active")
        throw new EvidenceReviewError(409,"stale_source","Source evidence changed or processing is inactive");
      if(!before.copyReady)throw new EvidenceReviewError(409,"source_copy_required","RockDB has not verified the prepared source copy");
      if(before.batches.length)throw new EvidenceReviewError(409,"batch_already_sealed","Fact groups cannot change after submission starts");
      const facts=sourceFacts(before);
      const errors=[...before.workflowBlockers,...sourceGroupBlockers(facts,input.groups)];
      if(errors.length)throw new EvidenceReviewError(400,"invalid_groups",errors.join(", "));
      const revision=Number(before.grouping?.revision??0)+1;
      await client.query(`INSERT INTO source_batch_grouping_revisions(cycle_id,revision,evidence_revision,groups,
        actor_user_id,request_id) VALUES($1,$2,$3,$4::jsonb,$5,$6)`,
        [before.cycle.id,revision,input.expectedRevision,JSON.stringify(input.groups),actor.topomareUserId,input.requestId]);
      return {revision,groups:input.groups};
    });
    if(!automaticSubmissionEnabled||
      !(await pool.query("SELECT rockingest_automation_allowed() AS allowed")).rows[0]?.allowed)return result;
    const after=await sourceDetail(pool,id);
    if(!after.source.documentId||!after.pages.length||!after.pages.every(page=>
      page.decision==="approved"))return result;
    try{return {...result,publication:await publishReadyGroups(id,actor,platform.context(request.headers),catalog)};}
    catch(error){return {...result,publication:{state:"failed",code:error instanceof Error&&"code" in error?
      String(error.code):"submission_failed"}};}
  }));
  app.post("/api/internal/sources/:id/batches/:batchId/retry",authorized("review",true,async request=>{
    const {id,batchId}=z.object({id:Id,batchId:Id}).strict().parse(request.params);
    const actor=evidenceActor(request),input=RetryInput.parse(request.body);
    await evidenceOperation(pool,actor,`source.batch.retry:${batchId}`,input,async client=>{
      const identity=await sourceIdentity(client,id);
      const batch=(await client.query(`SELECT b.* FROM source_group_batches b
        WHERE b.id=$1 AND (b.source_document_id=$2 OR b.source_document_id IN(
          SELECT source_document_id FROM web_snapshots WHERE web_source_id=$3))`,
        [batchId,identity.kind==="file"?id:null,identity.kind==="web"?id:null])).rows[0];
      if(!batch)throw new EvidenceReviewError(404,"batch_not_found","Batch does not belong to this source");
      const before=await sourceDetail(client,id,String(batch.source_document_id),String(batch.cycle_id));
      if(before.revision!==input.expectedRevision)throw new EvidenceReviewError(409,"stale_source","Source evidence changed; reload it");
      if(before.retired||before.cycle?.state!=="active")throw new EvidenceReviewError(409,"cycle_inactive","The cycle is no longer active");
      if(!before.copyReady||!before.pages.length||before.workflowBlockers.length||
        before.pages.some(page=>page.decision!=="approved")||
        currentGroupRevision(before)!==batch.evidence_revision)
        throw new EvidenceReviewError(409,"stale_group","The sealed group no longer matches approved source evidence");
      if(batch.actor_user_id!==actor.topomareUserId)throw new EvidenceReviewError(403,"approving_user_required","The user who sealed this proposal must retry it");
      await client.query(`INSERT INTO source_group_retry_requests(batch_id,source_id,evidence_revision,actor_user_id,request_id)
        VALUES($1,$2,$3,$4,$5)`,[batchId,id,input.expectedRevision,actor.topomareUserId,input.requestId]);
      return {batchId};
    });
    const batch=(await pool.query("SELECT * FROM source_group_batches WHERE id=$1",[batchId])).rows[0];
    return submitSealedGroup(batch,actor,platform.context(request.headers),catalog,pool,
      (client,sealed)=>assertSealedGroupCurrent(client,id,sealed));
  }));
  app.get("/api/internal/source-settings",authorized("read",false,async request=>{
    evidenceActor(request);
    const [readiness,installed]=await Promise.all([
      pool.query(`SELECT CASE WHEN status='ready' THEN 'ready' WHEN status IS NULL THEN 'unknown' ELSE 'degraded' END AS status,
        occurred_at AS "lastCheckedAt",error_code AS "errorCode"
        FROM codex_runtime_events WHERE event_type IN ('readiness','auth_failure')
        ORDER BY occurred_at DESC LIMIT 1`),
      pool.query(`SELECT account_fingerprint AS "accountFingerprint",completed_at AS "installedAt"
        FROM codex_auth_sessions WHERE status='succeeded' ORDER BY completed_at DESC,id DESC LIMIT 1`)
    ]);
    return {readiness:readiness.rows[0]??{status:"unknown",lastCheckedAt:null,errorCode:null},
      installed:installed.rows[0]??null};
  }));
  app.get("/api/internal/automation-control",authorized("operate",false,async request=>{
    evidenceActor(request);return (await pool.query("SELECT state,revision FROM source_automation_controls WHERE singleton")).rows[0];
  }));
  app.post("/api/internal/automation-control",authorized("operate",true,async request=>{
    const actor=evidenceActor(request),input=GlobalInput.parse(request.body);
    return evidenceOperation(pool,actor,"automation.control",input,async client=>{
      const current=(await client.query("SELECT state,revision FROM source_automation_controls WHERE singleton FOR UPDATE")).rows[0] as Row;
      if(Number(current.revision)!==input.expectedRevision)throw new EvidenceReviewError(409,"stale_automation","Automation control changed; reload");
      const next=input.action==="suspend"?"suspended":input.action==="continue"?"active":current.state;
      if(input.action==="end_all"){
        const cycles=(await client.query("UPDATE source_cycles SET state='ended',ended_at=now() WHERE state<>'ended' RETURNING id")).rows;
        if(cycles.length)await client.query(`UPDATE ingestion_runs SET status='failed',error_message='cycles_ended_by_operator',
          completed_at=now() WHERE id=ANY($1::uuid[]) AND status IN ('queued','processing')`,
          [cycles.map(cycle=>cycle.id)]);
        for(const cycle of cycles)await client.query(`INSERT INTO source_cycle_events(cycle_id,event_kind,actor_user_id)
          VALUES($1,'ended',$2)`,[cycle.id,actor.topomareUserId]);
      }
      await client.query("UPDATE source_automation_controls SET state=$1,revision=revision+1 WHERE singleton",[next]);
      await client.query(`INSERT INTO source_automation_events(event_kind,revision,actor_user_id)
        VALUES($1,$2,$3)`,[input.action==="suspend"?"suspended":input.action==="continue"?"continued":"ended_all",
          Number(current.revision)+1,actor.topomareUserId]);
      return {state:next,revision:Number(current.revision)+1};
    });
  }));
}
