import {ApprovedFactsEnvelopeSchema,FactCitationSchema,type ApprovedFactsEnvelope} from '@topomare/rockingest-core';
import {randomUUID} from 'node:crypto';
import {z} from 'zod';
import {boundFactWorkspace,type BoundWorkspace} from './factWorkspace.js';
import {evidenceHash,EvidenceReviewError,type EvidenceClient,type EvidencePool} from './evidenceReviewStore.js';
import {readRuntimeToken} from './runtimeSecret.js';
import type {TopomareBrowserUpstream,TopomareBrowserRequestContext} from './topomareBrowser.js';

export function deliveryCitations(facts:ApprovedFactsEnvelope['facts']){
  return facts.flatMap(fact=>{
    const refs=fact.citation.locator.supportingCitations;
    if(refs===undefined)return [fact.citation];
    const supporting=z.array(FactCitationSchema).max(500).parse(refs);
    if(supporting.some(c=>c.sourceDocumentId!==fact.citation.sourceDocumentId||c.locator.supportingCitations!==undefined))
      throw new EvidenceReviewError(409,'approval_seal_invalid','Supporting evidence must belong to the same captured source.');
    return [fact.citation,...supporting];
  });
}

async function boundedDeliveryJson(response:Response){
  const reader=response.body?.getReader();if(!reader)throw new Error('delivery_response_empty');
  let bytes=0;const parts:Uint8Array[]=[];
  try{while(true){const chunk=await reader.read();if(chunk.done)break;
    bytes+=chunk.value.byteLength;if(bytes>65536){await reader.cancel();throw new Error('delivery_response_too_large');}parts.push(chunk.value);}
    return JSON.parse(Buffer.concat(parts).toString('utf8')) as unknown;
  }finally{reader.releaseLock();}
}

export const DeliveryAuthorizationSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('platform.approved-delivery.v1'),
  id:z.string().uuid(),payloadSha256:z.string().regex(/^[a-f0-9]{64}$/u),idempotencyKey:z.string().uuid(),
  approvingUserId:z.string().uuid(),destination:z.literal('rockdb'),applicationKey:z.literal('climbing-ingest')}).strict();

export const ApprovalSealRequestSchema=z.object({schemaVersion:z.literal(1),contract:z.literal('rockingest.approval-seal.request.v1'),
  idempotencyKey:z.string().uuid(),payloadSha256:z.string().regex(/^[a-f0-9]{64}$/u),authorizationId:z.string().uuid()}).strict();

/** Private proof of a sealed human decision; this endpoint never creates one. */
export async function approvedDeliveryProof(database:EvidencePool,raw:unknown){
  const input=ApprovalSealRequestSchema.parse(raw),client=await database.connect();
  try{
    const row=(await client.query(`SELECT o.*,d.sha256 FROM approved_delivery_outbox o JOIN source_documents d ON d.id=o.source_document_id
      WHERE o.idempotency_key=$1 AND o.payload_sha256=$2 AND o.authorization_id=$3`,
      [input.idempotencyKey,input.payloadSha256,input.authorizationId])).rows[0];
    if(!row||row.state==='revoked')throw new EvidenceReviewError(409,'approval_seal_unavailable','The sealed approval is unavailable.');
    if((await client.query(`SELECT 1 FROM source_retirements WHERE source_id=$1 OR source_id IN(
      SELECT web_source_id FROM web_snapshots WHERE source_document_id=$1)`,[row.source_document_id])).rows.length)
      throw new EvidenceReviewError(409,'approval_source_retired','This source has been retired.');
    const payload=ApprovedFactsEnvelopeSchema.parse(row.payload_json);
    if(evidenceHash(payload)!==input.payloadSha256||payload.sourceSha256!==row.sha256||payload.submittedByUserId!==row.approving_user_id)
      throw new EvidenceReviewError(409,'approval_seal_invalid','The sealed approval binding is invalid.');
    const legacySources=new Map<string,BoundWorkspace>();
    for(const fact of payload.facts){
      const approval=fact.approval;
      const proof=approval.kind==='fact_decision'?(await client.query(`SELECT * FROM fact_decisions WHERE id=$1 AND decision='approved'
        AND reviewer_user_id=$2 AND source_document_id=$3 AND fact_sha256=$4 AND evidence_sha256=$5`,
        [approval.id,approval.actorUserId,approval.documentId,approval.factSha256,approval.evidenceSha256])).rows[0]:
        (await client.query(`SELECT id FROM topo_export_approvals WHERE id=$1 AND approved_by_user_id=$2 AND source_document_id=$3`,
          [approval.id,approval.actorUserId,approval.documentId])).rows[0];
      if(!proof)throw new EvidenceReviewError(409,'approval_seal_invalid','A human approval in the seal is unavailable.');
      if(approval.kind==='fact_decision'&&(evidenceHash(proof.value_json)!==evidenceHash(fact.value)||
        proof.subject_key!==fact.subjectKey||proof.field_name!==fact.field))
        throw new EvidenceReviewError(409,'approval_seal_invalid','The value differs from its original human approval.');
      if(approval.kind==='topo_export'){
        let original=legacySources.get(approval.documentId);
        if(!original){original=await boundFactWorkspace(client,payload.sourceId,approval.documentId,{includeRemoved:false});legacySources.set(approval.documentId,original);}
        if(!original.subjects.some(subject=>subject.key===fact.subjectKey&&subject.kind===fact.subjectKind&&subject.facts.some(candidate=>candidate.field===fact.field&&
          evidenceHash(candidate.value)===evidenceHash(fact.value)&&candidate.approval?.id===approval.id)))
          throw new EvidenceReviewError(409,'approval_seal_invalid','The value does not belong to the original approved source export.');
      }
    }
    const citations=deliveryCitations(payload.facts);
    const citationPages=(await client.query(`SELECT id,source_document_id FROM source_pages WHERE id=ANY($1::uuid[])`,
      [[...new Set(citations.map(citation=>citation.pageId))]])).rows;
    const citationDocuments=new Map(citationPages.map(page=>[String(page.id),String(page.source_document_id)]));
    if(citations.some(citation=>citationDocuments.get(citation.pageId)!==citation.sourceDocumentId))
      throw new EvidenceReviewError(409,'approval_seal_invalid','A citation does not belong to its declared source.');
    const sourceIds=[...new Set([payload.sourceDocumentId,...payload.facts.flatMap(fact=>[fact.approval.documentId,fact.citation.sourceDocumentId])])];
    const sources=(await client.query('SELECT id AS "sourceDocumentId",sha256 FROM source_documents WHERE id=ANY($1::uuid[]) ORDER BY id',[sourceIds])).rows;
    if(sources.length!==sourceIds.length)throw new EvidenceReviewError(409,'approval_seal_invalid','An original approval source is unavailable.');
    const unsigned={schemaVersion:1,contract:'rockingest.approval-seal.v1',idempotencyKey:input.idempotencyKey,
      payloadSha256:input.payloadSha256,authorizationId:input.authorizationId,sourceDocumentId:payload.sourceDocumentId,
      sourceSha256:payload.sourceSha256,approvingUserId:payload.submittedByUserId,factCount:payload.facts.length,
      sources,generatedAt:new Date().toISOString(),expiresAt:new Date(Date.now()+120_000).toISOString()};
    return {...unsigned,evidenceSha256:evidenceHash(unsigned)};
  }finally{client.release();}
}

export function approvedFactPayloads(workspace:BoundWorkspace,actorUserId:string):ApprovedFactsEnvelope[]{
  if(!workspace.documentId||!workspace.runId||!workspace.sourceSha256)return [];
  const selected=workspace.subjects.flatMap(subject=>subject.facts.filter(fact=>fact.decision==='approved'&&fact.approval)
    .map(fact=>({subjectKey:subject.key,subjectKind:subject.kind,field:fact.field,value:fact.value,removed:fact.removed,
      uncertain:fact.uncertain,verificationNote:fact.verificationNote,
      factSha256:fact.factSha256,citation:fact.citation,approval:fact.approval!})));
  selected.sort((left,right)=>`${left.subjectKey}/${left.field}`.localeCompare(`${right.subjectKey}/${right.field}`));
  const payloads:ApprovedFactsEnvelope[]=[];
  let chunk:typeof selected=[];
  const append=()=>{if(!chunk.length)return;payloads.push(ApprovedFactsEnvelopeSchema.parse({
    schemaVersion:1,contract:'rockingest.approved-facts.v1',sourceSystem:'CLIMBING_INGEST',
    sourceId:workspace.sourceId,sourceDocumentId:workspace.documentId,ingestionRunId:workspace.runId,
    sourceSha256:workspace.sourceSha256,idempotencyKey:randomUUID(),submittedByUserId:actorUserId,
    facts:chunk}));chunk=[];};
  for(const fact of selected){
    if(chunk.length>=500||Buffer.byteLength(JSON.stringify([...chunk,fact]))>1_500_000)append();
    if(Buffer.byteLength(JSON.stringify(fact))>1_500_000)throw new EvidenceReviewError(409,'delivery_fact_too_large','The selected evidence is too large to seal.');
    chunk.push(fact);
  }
  append();
  return payloads;
}

/** Called inside the fact decision transaction, under the real browser actor. */
export async function sealApprovedDeliveries(client:EvidenceClient,sourceId:string,actorUserId:string,
  platform:TopomareBrowserUpstream,context:TopomareBrowserRequestContext){
  const workspace=await boundFactWorkspace(client,sourceId),result:string[]=[];
  const sent=(await client.query(`SELECT payload_json FROM approved_delivery_outbox WHERE source_document_id=$1`,[workspace.documentId])).rows;
  const existing=new Set(sent.flatMap(row=>ApprovedFactsEnvelopeSchema.parse(row.payload_json).facts
    .map(fact=>`${fact.subjectKey}/${fact.field}/${fact.factSha256}/${fact.approval.id}`)));
  for(const original of approvedFactPayloads(workspace,actorUserId)){
    const payload={...original,facts:original.facts.filter(fact=>!existing.has(`${fact.subjectKey}/${fact.field}/${fact.factSha256}/${fact.approval.id}`))};
    if(!payload.facts.length)continue;
    const payloadSha256=evidenceHash(payload);
    const response=await platform.fetch({method:'POST',pathAndQuery:'/v1/integrations/climbing-ingest/approved-delivery-authorizations',
      context,contentType:'application/json',body:JSON.stringify({payloadSha256,idempotencyKey:payload.idempotencyKey,destination:'rockdb'})});
    if(!response.ok)throw new EvidenceReviewError(503,'delivery_authorization_unavailable','Approval authorization is temporarily unavailable. Your selected facts remain pending.');
    const authorization=DeliveryAuthorizationSchema.parse(await boundedDeliveryJson(response));
    if(authorization.approvingUserId!==actorUserId||authorization.payloadSha256!==payloadSha256||authorization.idempotencyKey!==payload.idempotencyKey)
      throw new EvidenceReviewError(502,'delivery_authorization_invalid','Platform returned an inconsistent approval authorization.');
    const current=await boundFactWorkspace(client,sourceId);
    if(current.documentId!==workspace.documentId||current.runId!==workspace.runId||
      payload.facts.some(fact=>!current.subjects.some(subject=>subject.key===fact.subjectKey&&subject.facts.some(now=>now.field===fact.field&&
        now.factSha256===fact.factSha256&&now.approval?.id===fact.approval.id))))
      throw new EvidenceReviewError(409,'approval_source_changed','The source changed while approval was being sealed. Review the current facts.');
    const row=(await client.query(`INSERT INTO approved_delivery_outbox(source_document_id,ingestion_run_id,approving_user_id,
      payload_json,payload_sha256,authorization_id,idempotency_key,state)
      VALUES($1,$2,$3,$4::jsonb,$5,$6,$7,'queued') ON CONFLICT(source_document_id,payload_sha256) DO NOTHING RETURNING id`,[
      workspace.documentId,workspace.runId,actorUserId,JSON.stringify(payload),payloadSha256,authorization.id,payload.idempotencyKey])).rows[0];
    if(row)result.push(String(row.id));
  }
  return result;
}

export async function deliverApprovedFactsOnce(database:EvidencePool):Promise<boolean>{
  const origin=process.env.ROCKDB_APPROVED_DELIVERY_ORIGIN,tokenFile=process.env.ROCKDB_APPROVED_DELIVERY_TOKEN_FILE;
  if(!origin||!tokenFile)return false;
  const client=await database.connect();let row:Record<string,any>|undefined;
  try{
    await client.query('BEGIN');
    if(!(await client.query('SELECT rockingest_automation_allowed() AS allowed')).rows[0]?.allowed){await client.query('COMMIT');return false;}
    row=(await client.query(`SELECT * FROM approved_delivery_outbox WHERE
      (state IN('queued','waiting') AND next_attempt_at<=now()) OR (state='delivering' AND lease_expires_at<now())
      ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1`)).rows[0];
    if(!row){await client.query('COMMIT');return false;}
    await client.query(`UPDATE approved_delivery_outbox SET state='delivering',lease_expires_at=now()+interval '60 seconds',
      attempt_count=attempt_count+1 WHERE id=$1`,[row.id]);await client.query('COMMIT');
    const retired=(await client.query(`SELECT 1 FROM source_retirements WHERE source_id=$1 OR source_id IN(
      SELECT web_source_id FROM web_snapshots WHERE source_document_id=$1)`,[row.source_document_id])).rows.length;
    if(retired)throw new EvidenceReviewError(409,'delivery_source_retired','Source was retired.');
    const payload=ApprovedFactsEnvelopeSchema.parse(row.payload_json);
    if(evidenceHash(payload)!==row.payload_sha256||payload.submittedByUserId!==row.approving_user_id)
      throw new EvidenceReviewError(409,'delivery_seal_invalid','The approval seal is invalid.');
    if(!(await client.query('SELECT 1 FROM source_copy_receipts WHERE source_document_id=$1 AND prepared_sha256=$2',
      [payload.sourceDocumentId,payload.sourceSha256])).rows.length)
      throw new EvidenceReviewError(503,'delivery_source_copy_wait','The source copy is being transferred.');
    const token=await readRuntimeToken(tokenFile);
    const response=await fetch(new URL('/v1/catalog/approved-deliveries',origin),{method:'POST',
      headers:{'content-type':'application/json',authorization:`Bearer ${token}`},
      body:JSON.stringify({schemaVersion:1,contract:'catalog.approved-delivery.v1',authorizationId:row.authorization_id,payload}),
      redirect:'error',signal:AbortSignal.timeout(20_000)});
    if(!response.ok){let code='delivery_waiting';
      if(response.status===403){const body=z.object({error:z.string()}).passthrough().safeParse(await boundedDeliveryJson(response));
        code=body.success&&body.data.error==='delivery_authorization_revoked'?'delivery_authorization_revoked':'delivery_permission_wait';}
      throw new EvidenceReviewError(response.status,code,'RockDB delivery is waiting.');}
    const receipt=z.object({id:z.string().uuid(),payloadSha256:z.string(),idempotencyKey:z.string().uuid()}).passthrough().parse(await boundedDeliveryJson(response));
    if(receipt.payloadSha256!==row.payload_sha256||receipt.idempotencyKey!==payload.idempotencyKey)
      throw new EvidenceReviewError(502,'delivery_receipt_invalid','RockDB returned an inconsistent delivery receipt.');
    await client.query(`UPDATE approved_delivery_outbox SET state='delivered',receipt=$2::jsonb,delivered_at=now(),
      error_code=NULL,lease_expires_at=NULL WHERE id=$1`,[row.id,JSON.stringify(receipt)]);
    return true;
  }catch(error){
    await client.query('ROLLBACK').catch(()=>undefined);
    if(row){const code=error instanceof EvidenceReviewError?error.code:'delivery_waiting';
      await client.query(`UPDATE approved_delivery_outbox SET state=$2,error_code=$3,lease_expires_at=NULL,
        next_attempt_at=now()+interval '60 seconds' WHERE id=$1`,[row.id,['delivery_authorization_revoked','delivery_source_retired','delivery_seal_invalid'].includes(code)?'revoked':'waiting',code]);}
    return false;
  }finally{client.release();}
}
