import { createHash } from "node:crypto";
import { z } from "zod";
import { canonicalJson } from "./rockdb-contract/canonical-json.js";
import { config } from "./config.js";
import { pool } from "./db.js";
import { readRuntimeToken } from "./runtimeSecret.js";
import { openStorageFileInsideRoot } from "./routes/documents.js";
import type {Pool} from 'pg';
import {workflowOutput,type WorkflowClaim} from './workflow.js';

const Hash=z.string().regex(/^[a-f0-9]{64}$/u);
const Receipt=z.object({contract:z.literal("topomare.rockdb.source-copy.v1"),
  sourceDocumentId:z.string().uuid(),sha256:Hash,sizeBytes:z.number().int().nonnegative(),
  objectKey:z.string(),verifiedAt:z.string().datetime({offset:true}),receiptSha256:Hash}).strict();
const Progress=z.object({offset:z.number().int().nonnegative(),complete:z.boolean(),receipt:Receipt.nullable()}).strict();
const CHUNK=1_048_576;

async function jsonResponse<T>(response:Response,schema:z.ZodType<T,z.ZodTypeDef,unknown>):Promise<T>{
  if(!response.ok)throw new Error(`RockDB source-copy transfer returned HTTP ${response.status}`);
  return schema.parse(await response.json());
}

async function transferOne(source:{id:string;sha256:string;storage_path:string},origin:string,token:string,
  hooks?:{checkpoint:(offset:number)=>Promise<void>;receipt:(receipt:z.infer<typeof Receipt>)=>Promise<void>}){
  const handle=await openStorageFileInsideRoot(config.STORAGE_DIR,source.storage_path);
  try{
    const metadata=await handle.stat();
    if(!metadata.isFile()||metadata.size>10_000_000_000)throw new Error("Prepared source is outside the transfer limit");
    const headers={authorization:`Bearer ${token}`};
    const endpoint=`${origin}/v1/source-copies/${source.id}`;
    let progress=await jsonResponse(await fetch(endpoint,{method:"POST",redirect:"error",
      headers:{...headers,"content-type":"application/json"},body:JSON.stringify({
        sourceDocumentId:source.id,sha256:source.sha256,sizeBytes:metadata.size
      }),signal:AbortSignal.timeout(30_000)}),Progress);
    while(!progress.complete&&progress.offset<metadata.size){
      const length=Math.min(CHUNK,metadata.size-progress.offset),bytes=Buffer.allocUnsafe(length);
      let filled=0;
      while(filled<length){
        const read=await handle.read(bytes,filled,length-filled,progress.offset+filled);
        if(!read.bytesRead)throw new Error("Prepared source changed during transfer");
        filled+=read.bytesRead;
      }
      const hash=createHash("sha256").update(bytes).digest("hex");
      const next=await jsonResponse(await fetch(`${endpoint}/chunks/${progress.offset}`,{
        method:"PUT",redirect:"error",headers:{...headers,"content-type":"application/octet-stream","x-chunk-sha256":hash},
        body:bytes,signal:AbortSignal.timeout(30_000)}),Progress);
      if(next.offset!==progress.offset+length)throw new Error("RockDB source-copy offset did not advance");
      progress=next;
      if(hooks&&!progress.complete&&progress.offset<metadata.size){
        await hooks.checkpoint(progress.offset);return;
      }
    }
    const receipt=progress.receipt??await jsonResponse(await fetch(`${endpoint}/complete`,{
      method:"POST",redirect:"error",headers,signal:AbortSignal.timeout(300_000)}),Receipt);
    const {receiptSha256,...unsigned}=receipt;
    if(receipt.sourceDocumentId!==source.id||receipt.sha256!==source.sha256||
      receipt.sizeBytes!==metadata.size||receipt.objectKey!==`source-copies/objects/${source.sha256}`||
      receiptSha256!==createHash("sha256").update(canonicalJson(unsigned)).digest("hex"))
      throw new Error("RockDB returned an unbound source-copy receipt");
    if(hooks){await hooks.receipt(receipt);return;}
    await pool.query(`INSERT INTO source_copy_receipts(source_document_id,prepared_sha256,size_bytes,rockdb_receipt)
      VALUES($1,$2,$3,$4::jsonb) ON CONFLICT(source_document_id,prepared_sha256) DO NOTHING`,
      [source.id,source.sha256,metadata.size,JSON.stringify(receipt)]);
  }finally{await handle.close();}
}

/** One bounded, idempotent chunk; no network wait holds a database transaction. */
export async function advanceSourceCopy(pool:Pool,claim:WorkflowClaim):Promise<void>{
  if(!config.ROCKDB_SOURCE_COPY_ORIGIN||!config.ROCKDB_SOURCE_COPY_TOKEN_FILE)
    throw new Error('source_copy_configuration_unavailable');
  const source=await workflowOutput(pool,claim,async client=>{
    const row=(await client.query<{id:string;sha256:string;storage_path:string}>(
      'SELECT id,sha256,storage_path FROM source_documents WHERE id=$1',[claim.task.input.sourceDocumentId])).rows[0];
    if(!row)throw new Error('source_copy_input_missing');
    return row;
  });
  const token=await readRuntimeToken(config.ROCKDB_SOURCE_COPY_TOKEN_FILE);
  await transferOne(source,config.ROCKDB_SOURCE_COPY_ORIGIN,token,{
    checkpoint:offset=>workflowOutput(pool,claim,async client=>{
      await claim.checkpoint(client,'copy:'+offset,{sourceDocumentId:source.id,sha256:source.sha256,offset});
      await claim.defer(client,'source_copy_chunk_complete');
    }),
    receipt:receipt=>workflowOutput(pool,claim,async client=>{
      await client.query(`INSERT INTO source_copy_receipts(source_document_id,prepared_sha256,size_bytes,rockdb_receipt)
        VALUES($1,$2,$3,$4) ON CONFLICT(source_document_id,prepared_sha256) DO NOTHING`,
        [source.id,source.sha256,receipt.sizeBytes,receipt]);
      await claim.finish(client,{sourceDocumentId:source.id,sha256:source.sha256,receiptSha256:receipt.receiptSha256});
    })
  });
}

let running=false;
let scanOffset=0;
export async function transferPreparedSourcesOnce():Promise<void>{
  if(running||!config.ROCKDB_SOURCE_COPY_ORIGIN||!config.ROCKDB_SOURCE_COPY_TOKEN_FILE)return;
  running=true;
  try{
    const source=(await pool.query(`SELECT d.id,d.sha256,d.storage_path FROM source_documents d
      WHERE d.status='processed' AND rockingest_automation_allowed()
        AND NOT EXISTS(SELECT 1 FROM ingestion_runs r JOIN workflow_runs w ON w.id=r.workflow_run_id
          WHERE r.source_document_id=d.id AND w.state IN('active','suspended'))
        AND (EXISTS(SELECT 1 FROM source_cycles c WHERE c.source_document_id=d.id AND c.state='active')
          OR EXISTS(SELECT 1 FROM approved_delivery_outbox o WHERE o.state IN('queued','waiting','delivering')
            AND (o.source_document_id=d.id OR EXISTS(SELECT 1 FROM jsonb_array_elements(o.payload_json->'facts') fact
              WHERE fact#>>'{approval,documentId}'=d.id::text OR fact#>>'{citation,sourceDocumentId}'=d.id::text))))
        AND NOT EXISTS(SELECT 1 FROM source_purge_intents i WHERE i.source_document_id=d.id)
        AND NOT EXISTS(SELECT 1 FROM source_retirements t WHERE t.source_id=d.id OR EXISTS(
          SELECT 1 FROM web_snapshots s WHERE s.source_document_id=d.id AND s.web_source_id=t.source_id))
        AND NOT EXISTS(SELECT 1 FROM source_copy_receipts r
        WHERE r.source_document_id=d.id AND r.prepared_sha256=d.sha256)
        AND NOT EXISTS(SELECT 1 FROM source_purge_receipts p WHERE p.source_document_id=d.id)
      ORDER BY d.created_at,d.id LIMIT 1 OFFSET $1`,[scanOffset])).rows[0];
    if(!source){scanOffset=0;return;}
    const token=await readRuntimeToken(config.ROCKDB_SOURCE_COPY_TOKEN_FILE);
    try{await transferOne(source,config.ROCKDB_SOURCE_COPY_ORIGIN,token);scanOffset=0;}
    catch(error){scanOffset+=1;throw error;}
  }finally{running=false;}
}
