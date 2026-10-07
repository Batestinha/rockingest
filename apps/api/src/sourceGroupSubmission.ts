import { createHash, randomUUID } from "node:crypto";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { CatalogProposalEnvelopeV2Schema } from "./rockdb-contract/catalog-v2.js";
import { evidenceOperation, EvidenceReviewError, type EvidenceClient, type EvidencePool } from "./evidenceReviewStore.js";
import type { SubjectCatalogTransport } from "./subjectCatalogClient.js";
import type { TopomareBrowserRequestContext } from "./topomareBrowser.js";
import type { WorkspaceActor } from "./workspaceAuthorization.js";

type Row=Record<string,unknown>;
export type SourceGroupBatch=Row&{id:string;actor_user_id:string;envelope:unknown;envelope_sha256:string};
export interface SourceGroupDatabase extends EvidencePool {}

/** Send the exact sealed bytes under the original approving browser identity. */
export async function submitSealedGroup(batch:SourceGroupBatch,actor:WorkspaceActor,
  context:TopomareBrowserRequestContext,catalog:Pick<SubjectCatalogTransport,"submit">,
  database:SourceGroupDatabase,assertCurrent:(client:EvidenceClient,batch:SourceGroupBatch)=>Promise<void>){
  if(batch.actor_user_id!==actor.topomareUserId)
    throw new EvidenceReviewError(403,"approving_user_required","The user who sealed this proposal must retry it");
  const envelope=CatalogProposalEnvelopeV2Schema.parse(batch.envelope);
  const sealedHash=createHash("sha256").update(canonicalJson(envelope)).digest("hex");
  if(sealedHash!==batch.envelope_sha256||envelope.submittedByUserId!==actor.topomareUserId)
    throw new EvidenceReviewError(409,"batch_seal_invalid","The sealed proposal no longer matches its approving user or digest");
  const requestId=randomUUID();
  const auditInput={requestId,batchId:batch.id};
  return evidenceOperation(database,actor,`source.group.attempt:${batch.id}`,auditInput,async client=>{
  // Removal and cycle controls take this document lock inside evidenceOperation.
  // Keep it through the network send and immutable attempt so their ordering is exact.
  await client.query(`SELECT id FROM source_documents WHERE id=(
    SELECT source_document_id FROM source_group_batches WHERE id=$1) FOR UPDATE`,[batch.id]);
  const allowed=(await client.query(`SELECT 1 FROM source_group_batches b JOIN source_cycles c ON c.id=b.cycle_id
    WHERE b.id=$1 AND c.state='active' AND rockingest_automation_allowed()
      AND NOT EXISTS(SELECT 1 FROM source_group_abandonments a WHERE a.batch_id=b.id)
      AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=b.source_document_id)
      AND NOT EXISTS(SELECT 1 FROM source_retirements r WHERE r.source_id=b.source_document_id OR EXISTS(
        SELECT 1 FROM web_snapshots s WHERE s.source_document_id=b.source_document_id AND s.web_source_id=r.source_id))`,
    [batch.id])).rows.length;
  if(!allowed)throw new EvidenceReviewError(409,"batch_inactive","This group can no longer be submitted");
  if((await client.query("SELECT 1 FROM source_group_attempts WHERE batch_id=$1 AND state='succeeded'",[batch.id])).rows.length)
    return {id:batch.id,attempts:[],state:"succeeded"};
  await assertCurrent(client,batch);
  let state:"succeeded"|"failed"="failed",receipt:Row|null=null,errorCode:string|null=null;
  try{
    receipt=await catalog.submit(envelope,context) as Row;
    if(receipt.payloadSha256!==sealedHash)throw new EvidenceReviewError(502,"catalog_receipt_invalid","RockDB receipt does not match the sealed group");
    state="succeeded";
  }catch(error){errorCode=error instanceof EvidenceReviewError?error.code:"submission_failed";}
  await client.query(`INSERT INTO source_group_attempts(batch_id,actor_user_id,request_id,state,receipt,error_code)
      VALUES($1,$2,$3,$4,$5::jsonb,$6) ON CONFLICT DO NOTHING`,
      [batch.id,actor.topomareUserId,requestId,state,receipt?JSON.stringify(receipt):null,errorCode]);
  return {id:batch.id,attempts:[{state,receipt,errorCode}],state};
  });
}
